from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session
from typing import List, Optional
import os
import asyncio
import time
from database import get_db
from tables import Capture, ProjectFile, StitchedVideo
from utils.auth_helpers import get_current_user
from utils.logger import logger
from utils.insta360_processor import insta360_processor
from datetime import datetime, timezone
from models.projects import (
    StitchingStatusResponse, StitchedVideoResponse, StitchingConfiguration
)
from utils.s3_helpers import enhanced_s3_manager as s3_manager
from settings import settings
import glob
router = APIRouter(prefix="/stitching", tags=["stitching"])


# ============ STITCHING STATUS ENDPOINTS ============

@router.get("/{capture_id}/status", response_model=StitchingStatusResponse)
def get_stitching_status(
    capture_id: int,
    current_user: dict = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """Get stitching status for a capture."""
    user_id = current_user.get('user_id')
    logger.info(f"User {user_id} requesting stitching status for capture {capture_id}")
    
    try:
        capture = db.query(Capture).filter(Capture.id == capture_id).first()
        if not capture:
            raise HTTPException(status_code=404, detail="Capture not found")
        
        # Count .insv files for this capture
        video_count = db.query(ProjectFile).filter(
            ProjectFile.capture_id == capture_id,
            ProjectFile.file_type.like('%video%'),
            ProjectFile.file_name.like('%.insv')
        ).count()
        
        # Create response object matching StitchingStatusResponse model
        try:
            return StitchingStatusResponse(
                capture_id=capture.id,
                stitching_status=capture.stitching_status or 'pending',
                stitching_progress=capture.stitching_progress or 0,
                video_count=video_count,
                auto_stitch_enabled=capture.auto_stitch_enabled or False,
                stitching_started_at=capture.stitching_started_at,
                stitching_completed_at=capture.stitching_completed_at,
                stitching_error=capture.stitching_error
            )
        except Exception as e:
            logger.error(f"Error creating StitchingStatusResponse for capture {capture_id}: {str(e)}")
            # Return a basic response with safe defaults
            return StitchingStatusResponse(
                capture_id=capture.id,
                stitching_status='pending',
                stitching_progress=0,
                video_count=video_count,
                auto_stitch_enabled=True,
                stitching_started_at=None,
                stitching_completed_at=None,
                stitching_error=str(e)
            )
        
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error getting stitching status for capture {capture_id}: {str(e)}")
        raise HTTPException(status_code=500, detail=f"Failed to get stitching status: {str(e)}")

# ============ STITCHED VIDEOS ENDPOINTS ============

@router.get("/{capture_id}/videos", response_model=List[StitchedVideoResponse])
def get_stitched_videos(
    capture_id: int,
    current_user: dict = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """Get all stitched videos for a capture."""
    user_id = current_user.get('user_id')
    logger.info(f"User {user_id} requesting stitched videos for capture {capture_id}")
    
    try:
        # Verify capture exists
        capture = db.query(Capture).filter(Capture.id == capture_id).first()
        if not capture:
            raise HTTPException(status_code=404, detail="Capture not found")
        
        # Get stitched videos
        stitched_videos = db.query(StitchedVideo).filter(
            StitchedVideo.capture_id == capture_id
        ).order_by(StitchedVideo.created_at.desc()).all()
        
        return stitched_videos
        
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error getting stitched videos for capture {capture_id}: {str(e)}")
        raise HTTPException(status_code=500, detail=f"Failed to get stitched videos: {str(e)}")
# ============ BACKGROUND PROCESSING FUNCTIONS ============

# 🔧 NEW: Function to extract frames, run ffmpeg, and upload to S3
async def _extract_and_upload_360_frames(capture_id: int, project_id: int, stitched_video_path: str):
    """
    Extracts 360 frames from the stitched video, uploads them to S3,
    and updates the capture record in the database.
    """
    db = None
    local_frames_dir = None
    try:
        # 1. Update status to 'processing'
        db = next(get_db())
        capture = db.query(Capture).filter(Capture.id == capture_id).first()
        if not capture:
            logger.error(f"FRAME EXTRACTION: Capture {capture_id} not found.")
            return

        capture.frame_extraction_status = 'processing'
        db.commit()
        logger.info(f"🚀 FRAME EXTRACTION START: Capture {capture_id}")

        # 2. Setup local directory for frames
        base_temp_dir = os.path.dirname(stitched_video_path)
        local_frames_dir = os.path.join(base_temp_dir, "frames")
        os.makedirs(local_frames_dir, exist_ok=True)

        # 3. Construct and run FFmpeg command to extract frames at 2 FPS
        ffmpeg_cmd = [
            'ffmpeg',
            '-i', stitched_video_path,
            '-vf', 'fps=2',
            os.path.join(local_frames_dir, 'frame_%06d.jpg')
        ]
        
        logger.info(f"FRAME EXTRACTION: Running FFmpeg command for capture {capture_id}")
        process = await asyncio.create_subprocess_exec(
            *ffmpeg_cmd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE
        )
        
        stdout, stderr = await process.communicate()

        if process.returncode != 0:
            error_message = stderr.decode('utf-8', errors='ignore')
            logger.error(f"❌ FFmpeg failed for capture {capture_id}: {error_message}")
            raise RuntimeError(f"FFmpeg failed: {error_message}")

        logger.info(f"✅ FFmpeg completed successfully for capture {capture_id}")

        # 4. Find generated frames and prepare for upload
        frame_files = sorted(glob.glob(os.path.join(local_frames_dir, '*.jpg')))
        frame_count = len(frame_files)
        if frame_count == 0:
            raise RuntimeError("FFmpeg ran but no frames were generated.")
        
        logger.info(f"FRAME EXTRACTION: Found {frame_count} frames to upload.")
        
        # 5. Upload frames to S3 in parallel for maximum speed
        s3_prefix = f"{settings.s3_prefix}{project_id}/captures/{capture_id}/frames/"
        upload_tasks = []

        for frame_path in frame_files:
            frame_filename = os.path.basename(frame_path)
            s3_key = f"{s3_prefix}{frame_filename}"
            
            with open(frame_path, 'rb') as f:
                file_data = f.read()
                upload_tasks.append(
                    s3_manager.upload_file_object(file_data, s3_key, 'image/jpeg')
                )

        logger.info(f"FRAME EXTRACTION: Starting parallel upload of {frame_count} frames to '{s3_prefix}'...")
        upload_results = await asyncio.gather(*upload_tasks)

        if not all(upload_results):
            failed_uploads = upload_results.count(False)
            logger.error(f"❌ {failed_uploads} frame uploads failed for capture {capture_id}.")
            raise RuntimeError(f"{failed_uploads} out of {frame_count} frames failed to upload.")

        logger.info(f"✅ All {frame_count} frames uploaded successfully.")
        
        # 6. Update database with final status and S3 prefix
        capture.frame_extraction_status = 'complete'
        capture.frames_s3_prefix = s3_prefix
        capture.frame_count = frame_count
        capture.frame_extraction_error = None
        db.commit()

        logger.info(f"🎉 FRAME EXTRACTION SUCCESS: Capture {capture_id} completed.")

    except Exception as e:
        logger.error(f"❌ FRAME EXTRACTION FAILED: Capture {capture_id} - {str(e)}")
        if db:
            try:
                capture = db.query(Capture).filter(Capture.id == capture_id).first()
                if capture:
                    capture.frame_extraction_status = 'failed'
                    capture.frame_extraction_error = str(e)[:1023] # Truncate error if too long
                    db.commit()
            except Exception as db_error:
                 logger.error(f"Failed to update frame extraction status to 'failed': {str(db_error)}")
    finally:
        if db:
            db.close()

# ============ CORRECTED BACKGROUND STITCHING FUNCTIONS ============

async def _start_auto_stitching(capture_id: int, project_id: int):
    """🔧 CORRECTED: Background stitching that works with the fixed processors."""
    temp_dir = None
    db = None
    
    try:
        logger.info(f"🚀 AUTO-STITCHING START: Capture {capture_id}")
        
        # 🔧 CORRECTED: Use the fixed download method from insta360_processor
        local_paths, temp_dir = await insta360_processor.download_videos_for_stitching(capture_id, project_id)
        
        # Update progress - download complete
        from utils.insta360_processor import progress_monitor
        await progress_monitor.update_capture_progress(capture_id, 0, "processing")
        
        # Generate output path
        output_filename = f"stitched_video_{capture_id}_{int(time.time())}.mp4"
        output_path = os.path.join(temp_dir, output_filename)
        
        # 🔧 CORRECTED: Use appropriate configuration
        configuration = {
            'stitch_type': 'template',  # Start with fastest method
            'output_width': 1920,
            'output_height': 960,
            'enable_cuda': False,  # Disable for compatibility
            'enable_stitchfusion': True
        }
        
        
        # 🔧 CORRECTED: Use the fixed stitching method
        stitch_result = await insta360_processor.stitch_videos(
            local_paths, 
            output_path, 
            configuration,
            capture_id=capture_id  
        )
        
        if stitch_result['success']:
           
            # 🔧 CORRECTED: Use the fixed upload method
            upload_result = await insta360_processor.upload_stitched_video(
                output_path, capture_id, project_id, configuration['stitch_type']
            )
            
            if upload_result['success']:
                # 🔧 CORRECTED: Update database with proper connection management
                try:
                    db = next(get_db())
                    capture = db.query(Capture).filter(Capture.id == capture_id).first()
                    if capture:
                        capture.stitching_status = 'complete'
                        capture.stitching_completed_at = datetime.now(timezone.utc)
                        capture.stitching_progress = 100
                        db.commit()
                finally:
                    if db:
                        db.close()
                
                logger.info(f"🎉 AUTO-STITCHING SUCCESS: Capture {capture_id}")
            else:
                raise RuntimeError(f"Upload failed: {upload_result.get('error')}")
        else:
            raise RuntimeError(f"Stitching failed: {stitch_result.get('error')}")
        
    except Exception as e:
        logger.error(f"❌ AUTO-STITCHING FAILED: Capture {capture_id} - {str(e)}")
        
        # 🔧 CORRECTED: Update status with proper connection management
        try:
            from utils.insta360_processor import progress_monitor
            await progress_monitor.update_capture_progress(capture_id, 0, "failed")
            
            if not db:
                db = next(get_db())
            capture = db.query(Capture).filter(Capture.id == capture_id).first()
            if capture:
                capture.stitching_error = str(e)
                db.commit()
        except Exception as db_error:
            logger.error(f"Failed to update capture status: {str(db_error)}")
        finally:
            if db:
                db.close()
    
    finally:
        # 🔧 CORRECTED: Always clean up temp files using the fixed cleanup method
        if temp_dir:
            await insta360_processor.cleanup_temp_files(temp_dir)

def get_auto_stitching_function():
    """Export the corrected auto-stitching function for use in captures.py"""
    return _start_auto_stitching