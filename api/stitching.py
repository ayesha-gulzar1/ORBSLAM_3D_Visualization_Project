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
from datetime import datetime
from models.projects import (
    StitchingStatusResponse, StitchedVideoResponse, StitchingConfiguration
)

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

@router.get("/{capture_id}/progress-debug")
def get_progress_debug_info(
    capture_id: int,
    current_user: dict = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """Debug endpoint to show current progress status."""
    try:
        capture = db.query(Capture).filter(Capture.id == capture_id).first()
        if not capture:
            raise HTTPException(status_code=404, detail="Capture not found")
        
        return {
            "capture_id": capture_id,
            "current_progress": capture.stitching_progress or 0,
            "current_status": capture.stitching_status or 'pending',
            "explanation": {
                "progress": "Real-time progress from Insta360 SDK (0-100%)",
                "status": "Current processing status",
                "note": "Progress updates in real-time as SDK reports"
            }
        }
        
    except Exception as e:
        logger.error(f"Error getting progress debug info for capture {capture_id}: {str(e)}")
        raise HTTPException(status_code=500, detail=f"Failed to get progress debug info: {str(e)}")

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

# ============ URL REFRESH ENDPOINT ============

@router.post("/{capture_id}/refresh-urls")
def refresh_stitched_video_urls(
    capture_id: int,
    current_user: dict = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """Refresh S3 URLs for stitched videos to fix expired pre-signed URLs."""
    user_id = current_user.get('user_id')
    logger.info(f"User {user_id} refreshing URLs for capture {capture_id}")
    
    try:
        # Verify capture exists
        capture = db.query(Capture).filter(Capture.id == capture_id).first()
        if not capture:
            raise HTTPException(status_code=404, detail="Capture not found")
        
        # Get all stitched videos for this capture
        stitched_videos = db.query(StitchedVideo).filter(
            StitchedVideo.capture_id == capture_id
        ).all()
        
        if not stitched_videos:
            raise HTTPException(status_code=404, detail="No stitched videos found for this capture")
        
        # Refresh URLs for each video
        refreshed_videos = []
        from utils.s3_helpers import enhanced_s3_manager as s3_manager
        
        for video in stitched_videos:
            try:
                # Generate new direct URL (not pre-signed)
                new_url = s3_manager.get_public_url(video.s3_key, "video/mp4")
                
                # Update the video record
                video.s3_url = new_url
                refreshed_videos.append({
                    "id": video.id,
                    "file_name": video.file_name,
                    "old_url": video.s3_url,
                    "new_url": new_url
                })
                
                logger.info(f"✅ Refreshed URL for video {video.id}: {video.file_name}")
                
            except Exception as e:
                logger.error(f"❌ Failed to refresh URL for video {video.id}: {str(e)}")
                continue
        
        # Commit all changes
        db.commit()
        
        logger.info(f"✅ Refreshed {len(refreshed_videos)} video URLs for capture {capture_id}")
        
        return {
            "success": True,
            "message": f"Refreshed {len(refreshed_videos)} video URLs",
            "refreshed_videos": refreshed_videos
        }
        
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error refreshing URLs for capture {capture_id}: {str(e)}")
        raise HTTPException(status_code=500, detail=f"Failed to refresh URLs: {str(e)}")

# ============ BACKGROUND STITCHING FUNCTIONS ============

# stitching.py - JUST REPLACE your background functions with these corrected versions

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
        
        # Update progress - starting stitching (will be updated by real-time progress)
        # await progress_monitor.update_capture_progress(capture_id, 20, "processing")
        
        # 🔧 CORRECTED: Use the fixed stitching method
        stitch_result = await insta360_processor.stitch_videos(
            local_paths, 
            output_path, 
            configuration,
            capture_id=capture_id  # Pass capture_id for progress updates
        )
        
        if stitch_result['success']:
            # Update progress - stitching complete, starting upload (real-time progress will handle this)
            # await progress_monitor.update_capture_progress(capture_id, 95, "processing")
            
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
                        capture.stitching_completed_at = datetime.now()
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