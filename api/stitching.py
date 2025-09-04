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


# ============ FRAME EXTRACTION ENDPOINTS ============

@router.get("/{capture_id}/frame-status")
def get_frame_extraction_status(
    capture_id: int,
    current_user: dict = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """Get frame extraction status for a capture."""
    user_id = current_user.get('user_id')
    logger.info(f"User {user_id} requesting frame extraction status for capture {capture_id}")
    
    try:
        capture = db.query(Capture).filter(Capture.id == capture_id).first()
        if not capture:
            raise HTTPException(status_code=404, detail="Capture not found")
        
        return {
            "capture_id": capture_id,
            "frame_extraction_status": getattr(capture, 'frame_extraction_status', 'not_started'),
            "frames_s3_prefix": getattr(capture, 'frames_s3_prefix', None),
            "frame_count": getattr(capture, 'frame_count', 0),
            "frame_extraction_error": getattr(capture, 'frame_extraction_error', None)
        }
        
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error getting frame extraction status for capture {capture_id}: {str(e)}")
        raise HTTPException(status_code=500, detail=f"Failed to get frame extraction status: {str(e)}")


@router.post("/{capture_id}/extract-frames")
async def manual_extract_frames(
    capture_id: int,
    current_user: dict = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """Manually trigger frame extraction for a capture."""
    user_id = current_user.get('user_id')
    logger.info(f"User {user_id} manually triggering frame extraction for capture {capture_id}")
    
    try:
        capture = db.query(Capture).filter(Capture.id == capture_id).first()
        if not capture:
            raise HTTPException(status_code=404, detail="Capture not found")
        
        # Check if stitched video exists
        stitched_video = db.query(StitchedVideo).filter(
            StitchedVideo.capture_id == capture_id,
            StitchedVideo.is_active == True
        ).first()
        
        if not stitched_video:
            raise HTTPException(status_code=400, detail="No stitched video found for this capture")
        
        # Get project ID
        project_id = capture.project_id
        
        # Download the stitched video to extract frames from it
        try:
            # Download stitched video from S3 to temporary location
            import tempfile
            with tempfile.NamedTemporaryFile(suffix='.mp4', delete=False) as temp_video:
                video_data = await s3_manager.download_file_object(stitched_video.s3_url.split('amazonaws.com/')[-1])
                temp_video.write(video_data)
                temp_video_path = temp_video.name
            
            # Trigger frame extraction
            await _extract_and_upload_360_frames(
                capture_id, project_id, temp_video_path
            )
            
            return {
                "message": "Frame extraction completed",
                "capture_id": capture_id,
                "status": "complete"
            }
            
        except Exception as e:
            logger.error(f"Failed to download stitched video for frame extraction: {str(e)}")
            raise HTTPException(status_code=500, detail=f"Failed to start frame extraction: {str(e)}")
        
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error triggering frame extraction for capture {capture_id}: {str(e)}")
        raise HTTPException(status_code=500, detail=f"Failed to trigger frame extraction: {str(e)}")


# ============ BACKGROUND PROCESSING FUNCTIONS ============

async def _extract_and_upload_360_frames(capture_id: int, project_id: int, stitched_video_path: str):
    """
    Extracts 360 frames from the stitched video, uploads them to S3,
    and updates the capture record in the database.
    """
    db = None
    local_frames_dir = None
    temp_video_downloaded = None
    
    try:
        # 1. Update status to 'processing'
        db = next(get_db())
        capture = db.query(Capture).filter(Capture.id == capture_id).first()
        if not capture:
            logger.error(f"FRAME EXTRACTION: Capture {capture_id} not found.")
            return

        # Initialize frame extraction status if it doesn't exist
        if not hasattr(capture, 'frame_extraction_status'):
            logger.warning(f"frame_extraction_status column not found for capture {capture_id}")
            return
        
        capture.frame_extraction_status = 'processing'
        db.commit()
        logger.info(f"FRAME EXTRACTION START: Capture {capture_id}")

        # 2. Check if local video file exists, if not download from S3
        if not os.path.exists(stitched_video_path):
            logger.info(f"Local video file not found, downloading from S3 for capture {capture_id}")
            
            # Get stitched video from database
            stitched_video = db.query(StitchedVideo).filter(
                StitchedVideo.capture_id == capture_id,
                StitchedVideo.is_active == True
            ).first()
            
            if not stitched_video:
                raise RuntimeError("No stitched video found in database")
            
            # Download to temporary location
            import tempfile
            with tempfile.NamedTemporaryFile(suffix='.mp4', delete=False) as temp_file:
                s3_key = stitched_video.s3_key
                video_data = await s3_manager.download_file_object(s3_key)
                temp_file.write(video_data)
                temp_video_downloaded = temp_file.name
                stitched_video_path = temp_video_downloaded

        # 3. Setup local directory for frames
        base_temp_dir = os.path.dirname(stitched_video_path)
        local_frames_dir = os.path.join(base_temp_dir, "frames")
        os.makedirs(local_frames_dir, exist_ok=True)

        # 4. Construct and run FFmpeg command to extract frames at 2 FPS
        ffmpeg_cmd = [
            'ffmpeg',
            '-y',  # Overwrite output files
            '-i', stitched_video_path,
            '-vf', 'fps=2',
            '-q:v', '2',  # High quality
            os.path.join(local_frames_dir, 'frame_%06d.jpg')
        ]
        
        logger.info(f"FRAME EXTRACTION: Running FFmpeg command for capture {capture_id}")
        logger.info(f"FRAME EXTRACTION: Video path: {stitched_video_path}")
        
        process = await asyncio.create_subprocess_exec(
            *ffmpeg_cmd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE
        )
        
        stdout, stderr = await process.communicate()

        if process.returncode != 0:
            error_message = stderr.decode('utf-8', errors='ignore')
            logger.error(f"FFmpeg failed for capture {capture_id}: {error_message}")
            raise RuntimeError(f"FFmpeg failed: {error_message}")

        logger.info(f"FFmpeg completed successfully for capture {capture_id}")

        # 5. Find generated frames and prepare for upload
        frame_files = sorted(glob.glob(os.path.join(local_frames_dir, '*.jpg')))
        frame_count = len(frame_files)
        if frame_count == 0:
            raise RuntimeError("FFmpeg ran but no frames were generated.")
        
        logger.info(f"FRAME EXTRACTION: Found {frame_count} frames to upload.")
        
        # 6. Upload frames to S3 in parallel for maximum speed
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
        upload_results = await asyncio.gather(*upload_tasks, return_exceptions=True)

        # Check for failed uploads
        failed_count = sum(1 for result in upload_results if not result or isinstance(result, Exception))
        if failed_count > 0:
            logger.error(f"{failed_count} frame uploads failed for capture {capture_id}.")
            raise RuntimeError(f"{failed_count} out of {frame_count} frames failed to upload.")

        logger.info(f"All {frame_count} frames uploaded successfully.")
        
        # 7. Update database with final status and S3 prefix
        capture.frame_extraction_status = 'complete'
        capture.frames_s3_prefix = s3_prefix
        capture.frame_count = frame_count
        capture.frame_extraction_error = None
        db.commit()

        logger.info(f"FRAME EXTRACTION SUCCESS: Capture {capture_id} completed.")

    except Exception as e:
        logger.error(f"FRAME EXTRACTION FAILED: Capture {capture_id} - {str(e)}")
        if db:
            try:
                capture = db.query(Capture).filter(Capture.id == capture_id).first()
                if capture and hasattr(capture, 'frame_extraction_status'):
                    capture.frame_extraction_status = 'failed'
                    capture.frame_extraction_error = str(e)[:1023]  # Truncate error if too long
                    db.commit()
            except Exception as db_error:
                logger.error(f"Failed to update frame extraction status to 'failed': {str(db_error)}")
    finally:
        # Cleanup local frames directory
        if local_frames_dir and os.path.exists(local_frames_dir):
            try:
                import shutil
                shutil.rmtree(local_frames_dir)
                logger.info(f"Cleaned up local frames directory: {local_frames_dir}")
            except Exception as cleanup_error:
                logger.warning(f"Failed to cleanup frames directory: {str(cleanup_error)}")
        
        # Cleanup downloaded temp video file
        if temp_video_downloaded and os.path.exists(temp_video_downloaded):
            try:
                os.unlink(temp_video_downloaded)
                logger.info(f"Cleaned up downloaded temp video: {temp_video_downloaded}")
            except Exception as cleanup_error:
                logger.warning(f"Failed to cleanup temp video: {str(cleanup_error)}")
        
        if db:
            db.close()


async def _start_auto_stitching(capture_id: int, project_id: int):
    """FIXED: Background stitching that completes frame extraction before cleanup."""
    temp_dir = None
    db = None
    
    try:
        logger.info(f"AUTO-STITCHING START: Capture {capture_id}")
        
        # Use the fixed download method from insta360_processor
        local_paths, temp_dir = await insta360_processor.download_videos_for_stitching(capture_id, project_id)
        
        # Update progress - download complete
        from utils.insta360_processor import progress_monitor
        await progress_monitor.update_capture_progress(capture_id, 0, "processing")
        
        # Generate output path
        output_filename = f"stitched_video_{capture_id}_{int(time.time())}.mp4"
        output_path = os.path.join(temp_dir, output_filename)
        
        # Use appropriate configuration
        configuration = {
            'stitch_type': 'template',  # Start with fastest method
            'output_width': 1920,
            'output_height': 960,
            'enable_cuda': False,  # Disable for compatibility
            'enable_stitchfusion': True
        }
        
        # Use the fixed stitching method
        stitch_result = await insta360_processor.stitch_videos(
            local_paths, 
            output_path, 
            configuration,
            capture_id=capture_id  
        )
        
        if stitch_result['success']:
           
            # Use the fixed upload method
            upload_result = await insta360_processor.upload_stitched_video(
                output_path, capture_id, project_id, configuration['stitch_type']
            )
            
            if upload_result['success']:
                # Update database with proper connection management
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
                        db = None  # Reset to avoid double-close
                
                # === CRITICAL FIX: WAIT FOR FRAME EXTRACTION TO COMPLETE ===
                logger.info(f"AUTO-STITCHING SUCCESS: Starting frame extraction for capture {capture_id}")
                
                # FIXED: Use await instead of asyncio.create_task to wait for completion
                try:
                    await _extract_and_upload_360_frames(
                        capture_id, project_id, output_path
                    )
                    logger.info(f"FRAME EXTRACTION completed for capture {capture_id}")
                except Exception as frame_error:
                    logger.error(f"FRAME EXTRACTION failed for capture {capture_id}: {str(frame_error)}")
                    # Don't let frame extraction failure break stitching success
                
                logger.info(f"AUTO-STITCHING SUCCESS: Capture {capture_id}")
            else:
                raise RuntimeError(f"Upload failed: {upload_result.get('error')}")
        else:
            raise RuntimeError(f"Stitching failed: {stitch_result.get('error')}")
        
    except Exception as e:
        logger.error(f"AUTO-STITCHING FAILED: Capture {capture_id} - {str(e)}")
        
        # Update status with proper connection management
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
        # CLEANUP ONLY HAPPENS AFTER FRAME EXTRACTION IS COMPLETE
        if temp_dir:
            logger.info(f"CLEANUP: Starting cleanup for {temp_dir}")
            await insta360_processor.cleanup_temp_files(temp_dir)
            logger.info(f"CLEANUP: Completed cleanup for capture {capture_id}")


def get_auto_stitching_function():
    """Export the corrected auto-stitching function for use in captures.py"""
    return _start_auto_stitching