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

# ============ BACKGROUND STITCHING FUNCTIONS ============

async def _start_auto_stitching(capture_id: int, project_id: int):
    """Background task to start auto-stitching for a capture with progress monitoring."""
    try:
        logger.info(f"Starting auto-stitching for capture {capture_id}")
        
        # Import progress monitor
        from utils.insta360_processor import progress_monitor
        
        # Download videos for stitching
        local_paths, temp_dir = await insta360_processor.download_videos_for_stitching(capture_id, project_id)
        
        # Update progress - download complete
        await progress_monitor.update_capture_progress(capture_id, 10, "processing")
        
        # Generate output path
        output_filename = f"stitched_video_{capture_id}_{int(time.time())}.mp4"
        output_path = os.path.join(temp_dir, output_filename)
        
        # Configure stitching
        configuration = {
            'stitch_type': 'optflow',
            'output_width': 1920,
            'output_height': 960,
            'enable_cuda': True,
            'enable_stitchfusion': True
        }
        
        # Update progress - starting stitching
        await progress_monitor.update_capture_progress(capture_id, 15, "processing")
        
        # Perform stitching with progress monitoring
        stitch_result = await insta360_processor.stitch_videos(
            local_paths, 
            output_path, 
            configuration,
            capture_id=capture_id  # Pass capture_id for progress updates
        )
        
        if stitch_result['success']:
            # Update progress - stitching complete, starting upload
            await progress_monitor.update_capture_progress(capture_id, 95, "processing")
            
            # Upload stitched video
            upload_result = await insta360_processor.upload_stitched_video(
                output_path, capture_id, project_id, configuration['stitch_type']
            )
            
            if upload_result['success']:
                # Update capture status to complete
                db = next(get_db())
                capture = db.query(Capture).filter(Capture.id == capture_id).first()
                if capture:
                    capture.stitching_status = 'complete'
                    capture.stitching_completed_at = datetime.now()
                    capture.stitching_progress = 100
                    db.commit()
                
                logger.info(f"Auto-stitching completed successfully for capture {capture_id}")
            else:
                raise RuntimeError(f"Failed to upload stitched video: {upload_result.get('error')}")
        else:
            raise RuntimeError(f"Stitching failed: {stitch_result.get('error')}")
        
        # Clean up temp files
        await insta360_processor.cleanup_temp_files(temp_dir)
        
    except Exception as e:
        logger.error(f"Auto-stitching failed for capture {capture_id}: {str(e)}")
        
        # Update capture status to failed
        from utils.insta360_processor import progress_monitor
        await progress_monitor.update_capture_progress(capture_id, 0, "failed")
        try:
            db = next(get_db())
            capture = db.query(Capture).filter(Capture.id == capture_id).first()
            if capture:
                capture.stitching_error = str(e)
                db.commit()
        except Exception as db_error:
            logger.error(f"Failed to update capture status: {str(db_error)}")


# ============ EXPORT FUNCTIONS FOR USE IN OTHER MODULES ============

def get_auto_stitching_function():
    """Export the auto-stitching function for use in captures.py"""
    return _start_auto_stitching