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


# ============ STITCHING CONTROL ENDPOINTS ============

@router.post("/{capture_id}/start")
async def start_manual_stitching(
    capture_id: int,
    configuration: StitchingConfiguration,
    current_user: dict = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """Manually start stitching for a capture."""
    user_id = current_user.get('user_id')
    logger.info(f"User {user_id} manually starting stitching for capture {capture_id}")
    
    try:
        capture = db.query(Capture).filter(Capture.id == capture_id).first()
        if not capture:
            raise HTTPException(status_code=404, detail="Capture not found")
        
        # Check if enough videos are available
        video_count = db.query(ProjectFile).filter(
            ProjectFile.capture_id == capture_id,
            ProjectFile.file_type.like('%video%'),
            ProjectFile.file_name.like('%.insv')
        ).count()
        
        if video_count < 2:
            raise HTTPException(
                status_code=400, 
                detail=f"Need at least 2 .insv files for stitching, found: {video_count}"
            )
        
        # Update capture status
        capture.stitching_status = 'processing'
        capture.stitching_started_at = datetime.now()
        capture.stitching_progress = 0
        db.commit()
        
        # Start stitching in background
        asyncio.create_task(_start_manual_stitching(capture_id, capture.project_id, configuration))
        
        return {
            "message": "Stitching started successfully",
            "capture_id": capture_id,
            "video_count": video_count,
            "configuration": configuration.dict()
        }
        
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error starting manual stitching for capture {capture_id}: {str(e)}")
        raise HTTPException(status_code=500, detail=f"Failed to start stitching: {str(e)}")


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


@router.get("/{capture_id}/active-video", response_model=Optional[StitchedVideoResponse])
def get_active_stitched_video(
    capture_id: int,
    current_user: dict = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """Get the active (latest) stitched video for a capture."""
    user_id = current_user.get('user_id')
    logger.info(f"User {user_id} requesting active stitched video for capture {capture_id}")
    
    try:
        # Verify capture exists
        capture = db.query(Capture).filter(Capture.id == capture_id).first()
        if not capture:
            raise HTTPException(status_code=404, detail="Capture not found")
        
        # Get active stitched video
        active_video = db.query(StitchedVideo).filter(
            StitchedVideo.capture_id == capture_id,
            StitchedVideo.is_active == True
        ).first()
        
        return active_video
        
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error getting active stitched video for capture {capture_id}: {str(e)}")
        raise HTTPException(status_code=500, detail=f"Failed to get active stitched video: {str(e)}")


# ============ BACKGROUND STITCHING FUNCTIONS ============

async def _start_auto_stitching(capture_id: int, project_id: int):
    """Background task to start auto-stitching for a capture."""
    try:
        logger.info(f"Starting auto-stitching for capture {capture_id}")
        
        # Update capture status to processing
        db = next(get_db())
        capture = db.query(Capture).filter(Capture.id == capture_id).first()
        if not capture:
            logger.error(f"Capture {capture_id} not found for auto-stitching")
            return
        
        capture.stitching_status = 'processing'
        capture.stitching_started_at = datetime.now()
        db.commit()
        
        # Download videos for stitching
        local_paths, temp_dir = await insta360_processor.download_videos_for_stitching(capture_id, project_id)
        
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
        
        # Perform stitching
        stitch_result = await insta360_processor.stitch_videos(local_paths, output_path, configuration)
        
        if stitch_result['success']:
            # Upload stitched video
            upload_result = await insta360_processor.upload_stitched_video(
                output_path, capture_id, project_id, configuration['stitch_type']
            )
            
            if upload_result['success']:
                # Update capture status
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
        try:
            db = next(get_db())
            capture = db.query(Capture).filter(Capture.id == capture_id).first()
            if capture:
                capture.stitching_status = 'failed'
                capture.stitching_error = str(e)
                db.commit()
        except Exception as db_error:
            logger.error(f"Failed to update capture status: {str(db_error)}")


async def _start_manual_stitching(capture_id: int, project_id: int, configuration: StitchingConfiguration):
    """Background task for manual stitching."""
    try:
        logger.info(f"Starting manual stitching for capture {capture_id}")
        
        # Download videos for stitching
        local_paths, temp_dir = await insta360_processor.download_videos_for_stitching(capture_id, project_id)
        
        # Generate output path
        output_filename = f"stitched_video_{capture_id}_{int(time.time())}.mp4"
        output_path = os.path.join(temp_dir, output_filename)
        
        # Perform stitching
        stitch_result = await insta360_processor.stitch_videos(local_paths, output_path, configuration.dict())
        
        if stitch_result['success']:
            # Upload stitched video
            upload_result = await insta360_processor.upload_stitched_video(
                output_path, capture_id, project_id, configuration.stitch_type
            )
            
            if upload_result['success']:
                # Update capture status
                db = next(get_db())
                capture = db.query(Capture).filter(Capture.id == capture_id).first()
                if capture:
                    capture.stitching_status = 'complete'
                    capture.stitching_completed_at = datetime.now()
                    capture.stitching_progress = 100
                    db.commit()
                
                logger.info(f"Manual stitching completed successfully for capture {capture_id}")
            else:
                raise RuntimeError(f"Failed to upload stitched video: {upload_result.get('error')}")
        else:
            raise RuntimeError(f"Stitching failed: {stitch_result.get('error')}")
        
        # Clean up temp files
        await insta360_processor.cleanup_temp_files(temp_dir)
        
    except Exception as e:
        logger.error(f"Manual stitching failed for capture {capture_id}: {str(e)}")
        
        # Update capture status to failed
        try:
            db = next(get_db())
            capture = db.query(Capture).filter(Capture.id == capture_id).first()
            if capture:
                capture.stitching_status = 'failed'
                capture.stitching_error = str(e)
                db.commit()
        except Exception as db_error:
            logger.error(f"Failed to update capture status: {str(db_error)}")


# ============ EXPORT FUNCTIONS FOR USE IN OTHER MODULES ============

def get_auto_stitching_function():
    """Export the auto-stitching function for use in captures.py"""
    return _start_auto_stitching


def get_manual_stitching_function():
    """Export the manual stitching function for use in captures.py"""
    return _start_manual_stitching 