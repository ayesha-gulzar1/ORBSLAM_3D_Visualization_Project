from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session
from typing import List
import json
from datetime import datetime, timezone
from database import get_db
from tables import Capture, FloorPlan, ProjectFile
from utils.auth_helpers import get_current_user
from utils.logger import logger
from utils.orbslam_processor import orbslam_processor
from utils.trajectory_mapper import TrajectoryMapper
from models.projects import FileResponse, CaptureResponse
from utils.video_helpers import VideoHelper

# Create router for SLAM endpoints
router = APIRouter(prefix="/slam", tags=["slam"])

# Global progress tracking cache (shared with captures.py)
upload_progress_cache = {}

# ============ ENHANCED ORB-SLAM3 PROGRESS TRACKING ENDPOINTS ============

@router.get("/{capture_id}/orbslam-status")
async def get_orbslam_status(
    capture_id: int, 
    current_user: dict = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """Get detailed ORB-SLAM3 status with progress tracking for monitoring."""
    user_id = current_user.get('user_id')
    logger.info(f"User {user_id} requesting ORB-SLAM3 status for capture {capture_id}")
    
    capture = db.query(Capture).filter(Capture.id == capture_id).first()
    if not capture:
        raise HTTPException(status_code=404, detail="Capture not found")
    
    # Calculate processing time
    processing_time = None
    if capture.orbslam_started_at:
        end_time = capture.orbslam_completed_at or datetime.now(timezone.utc)
        processing_time = (end_time - capture.orbslam_started_at).total_seconds()
    
    # Determine if processing is currently active
    is_active = capture.orbslam_status == 'processing'
    
    # Get progress information with stage details
    progress_info = {
        "percentage": getattr(capture, 'orbslam_progress', 0),
        "stage": getattr(capture, 'orbslam_stage', 'pending'),
        "stage_description": _get_stage_description(getattr(capture, 'orbslam_stage', 'pending'))
    }
    
    return {
        "capture_id": capture_id,
        "status": capture.orbslam_status,
        "progress": progress_info,
        "started_at": capture.orbslam_started_at.isoformat() if capture.orbslam_started_at else None,
        "completed_at": capture.orbslam_completed_at.isoformat() if capture.orbslam_completed_at else None,
        "processing_time_seconds": round(processing_time, 2) if processing_time else None,
        "keyframes_detected": capture.orbslam_keyframes or 0,
        "has_trajectory": capture.orbslam_trajectory is not None,
        "error": capture.orbslam_error,
        "front_lens_video": capture.front_lens_video_s3_key,
        "is_running": is_active,
        "trajectory_files": {
            "keyframe_s3_url": capture.trajectory_keyframe_s3_url,
            "json_s3_url": capture.trajectory_json_s3_url,
            "uploaded_at": capture.trajectory_files_uploaded_at.isoformat() if capture.trajectory_files_uploaded_at else None
        } if capture.trajectory_keyframe_s3_url or capture.trajectory_json_s3_url else None
    }

@router.get("/{capture_id}/orbslam-progress")
async def get_orbslam_progress(
    capture_id: int,
    current_user: dict = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """Get real-time ORB-SLAM3 progress for live updates."""
    capture = db.query(Capture).filter(Capture.id == capture_id).first()
    if not capture:
        raise HTTPException(status_code=404, detail="Capture not found")
    
    # Get current progress
    current_progress = getattr(capture, 'orbslam_progress', 0)
    current_stage = getattr(capture, 'orbslam_stage', 'pending')
    
    # Calculate estimated time remaining
    estimated_time_remaining = None
    if capture.orbslam_started_at and current_progress > 0 and current_progress < 100:
        elapsed_time = (datetime.now(timezone.utc) - capture.orbslam_started_at).total_seconds()
        estimated_total_time = (elapsed_time / current_progress) * 100
        estimated_time_remaining = max(0, estimated_total_time - elapsed_time)
    
    return {
        "capture_id": capture_id,
        "progress_percentage": current_progress,
        "current_stage": current_stage,
        "stage_description": _get_stage_description(current_stage),
        "status": capture.orbslam_status,
        "keyframes_detected": capture.orbslam_keyframes or 0,
        "estimated_time_remaining_seconds": round(estimated_time_remaining) if estimated_time_remaining else None,
        "is_processing": capture.orbslam_status == 'processing',
        "last_updated": datetime.now(timezone.utc).isoformat(),
        "stage_breakdown": {
            "initialization": {"range": "0-10%", "description": "Setting up SLAM system"},
            "tracking": {"range": "10-70%", "description": "Processing video frames"},
            "mapping": {"range": "70-90%", "description": "Building 3D map"},
            "optimization": {"range": "90-100%", "description": "Optimizing trajectory"}
        }
    }

@router.get("/orbslam-monitor")
async def orbslam_monitor_all(
    current_user: dict = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """Monitor all active and recent ORB-SLAM3 processes."""
    user_id = current_user.get('user_id')
    logger.info(f"User {user_id} requesting ORB-SLAM3 monitor overview")
    
    # Get all captures with ORB-SLAM3 activity
    captures = db.query(Capture).filter(
        Capture.orbslam_status.in_(['processing', 'completed', 'failed', 'skipped'])
    ).order_by(Capture.orbslam_started_at.desc()).all()
    
    results = []
    active_count = 0
    
    for capture in captures:
        processing_time = None
        if capture.orbslam_started_at:
            end_time = capture.orbslam_completed_at or datetime.now(timezone.utc)
            processing_time = (end_time - capture.orbslam_started_at).total_seconds()
        
        is_active = capture.orbslam_status == 'processing'
        if is_active:
            active_count += 1
        
        progress = getattr(capture, 'orbslam_progress', 0)
        stage = getattr(capture, 'orbslam_stage', 'unknown')
        
        results.append({
            "capture_id": capture.id,
            "capture_name": capture.name,
            "project_id": capture.project_id,
            "status": capture.orbslam_status,
            "progress_percentage": progress,
            "current_stage": stage,
            "processing_time_seconds": round(processing_time, 2) if processing_time else None,
            "keyframes": capture.orbslam_keyframes or 0,
            "started_at": capture.orbslam_started_at.isoformat() if capture.orbslam_started_at else None,
            "is_active": is_active,
            "has_trajectory": capture.orbslam_trajectory is not None,
            "error": capture.orbslam_error if capture.orbslam_status == 'failed' else None
        })
    
    return {
        "orbslam_processes": results,
        "summary": {
            "total_processes": len(results),
            "active_processes": active_count,
            "completed_processes": len([r for r in results if r["status"] == "completed"]),
            "failed_processes": len([r for r in results if r["status"] == "failed"]),
            "skipped_processes": len([r for r in results if r["status"] == "skipped"])
        },
        "last_updated": datetime.now(timezone.utc).isoformat()
    }

def _get_stage_description(stage: str) -> str:
    """Get human-readable description for ORB-SLAM3 processing stages."""
    stage_descriptions = {
        'initialization': 'Initializing SLAM system and loading vocabulary',
        'tracking': 'Tracking camera motion through video frames',
        'mapping': 'Building 3D map and optimizing structure',
        'optimization': 'Final trajectory optimization and cleanup',
        'complete': 'Processing completed successfully',
        'failed': 'Processing failed with errors',
        'pending': 'Waiting to start processing'
    }
    return stage_descriptions.get(stage, f'Unknown stage: {stage}')



# +++++++++++++++++++++++++++++++++++++++++++++++++++++++++


@router.get("/{capture_id}/trajectory")
def get_capture_trajectory(
    capture_id: int,
    current_user: dict = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """Get ORB-SLAM3 trajectory mapped to floor plan for a capture."""
    user_id = current_user.get('user_id')
    logger.info(f"User {user_id} requesting trajectory for capture {capture_id}")
    
    try:
        capture = db.query(Capture).filter(Capture.id == capture_id).first()
        if not capture:
            raise HTTPException(status_code=404, detail="Capture not found")
        
        # Check ORB-SLAM3 status
        if capture.orbslam_status != 'completed':
            return {
                "capture_id": capture_id,
                "orbslam_status": capture.orbslam_status,
                "message": f"ORB-SLAM3 processing is {capture.orbslam_status}",
                "trajectory_available": False
            }
        
        # Get trajectory data
        trajectory_data = {}
        if capture.orbslam_trajectory:
            trajectory_data["raw_trajectory"] = json.loads(capture.orbslam_trajectory)
        
        if capture.orbslam_floor_plan_trajectory:
            trajectory_data["floor_plan_trajectory"] = json.loads(capture.orbslam_floor_plan_trajectory)
        
        if not trajectory_data:
            raise HTTPException(status_code=404, detail="No trajectory data available")
        
        # Get statistics
        stats = {}
        if capture.orbslam_floor_plan_trajectory:
            floor_plan_data = json.loads(capture.orbslam_floor_plan_trajectory)
            stats = floor_plan_data.get("trajectory", {}).get("statistics", {})
        
        # Include S3 file URLs if available
        s3_files = {}
        if capture.trajectory_s3_urls:
            s3_files = json.loads(capture.trajectory_s3_urls)
        
        logger.info(f"Retrieved trajectory for capture {capture_id}")
        
        return {
            "capture_id": capture_id,
            "orbslam_status": capture.orbslam_status,
            "processing_info": {
                "keyframes": capture.orbslam_keyframes,
                "processing_time_seconds": capture.orbslam_processing_time,
                "completed_at": capture.orbslam_completed_at,
            },
            "trajectory_data": trajectory_data,
            "statistics": stats,
            "s3_files": s3_files,  # NEW: Include S3 file URLs
            "direct_download_urls": {   # NEW: Direct access URLs
                "camera_trajectory": capture.trajectory_camera_s3_url,
                "keyframe_trajectory": capture.trajectory_keyframe_s3_url,
                "trajectory_json": capture.trajectory_json_s3_url
            },
            "message": "Trajectory data retrieved successfully"
        }
        
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error retrieving trajectory for capture {capture_id}: {str(e)}")
        raise HTTPException(status_code=500, detail=f"Failed to retrieve trajectory: {str(e)}")
    
@router.get("/{capture_id}/trajectory/floor-plan")
def get_floor_plan_trajectory(
    capture_id: int,
    current_user: dict = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """Get trajectory mapped to floor plan for visualization."""
    user_id = current_user.get('user_id')
    logger.info(f"User {user_id} requesting floor plan trajectory for capture {capture_id}")
    
    try:
        capture = db.query(Capture).filter(Capture.id == capture_id).first()
        if not capture:
            raise HTTPException(status_code=404, detail="Capture not found")
        
        if not capture.orbslam_floor_plan_trajectory:
            raise HTTPException(status_code=404, detail="No floor plan trajectory available")
        
        floor_plan_data = json.loads(capture.orbslam_floor_plan_trajectory)
        
        return {
            "capture_id": capture_id,
            "floor_plan_overlay": floor_plan_data,
            "ready_for_visualization": True,
            "usage_instructions": {
                "frontend": "Use trajectory.visualization_data.full_path to draw on floor plan",
                "coordinates": "Pixel coordinates relative to floor plan image",
                "start_point": floor_plan_data.get("trajectory", {}).get("visualization_data", {}).get("start_point"),
                "end_point": floor_plan_data.get("trajectory", {}).get("visualization_data", {}).get("end_point")
            }
        }
        
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error retrieving floor plan trajectory for capture {capture_id}: {str(e)}")
        raise HTTPException(status_code=500, detail=f"Failed to retrieve floor plan trajectory: {str(e)}")        

# ============ EXISTING ENDPOINTS (unchanged) ============


async def process_orbslam_background(front_lens_video: dict, capture_id: int):
    """Enhanced background task with progress tracking integration."""
    
    # Use Python's standard library for timezone-aware datetimes
    from datetime import timezone

    db = next(get_db())
    try:
        logger.info(f"Background ORB-SLAM3 processing started for capture {capture_id}")
        
        # Get capture data for calibration info
        capture = db.query(Capture).filter(Capture.id == capture_id).first()
        if not capture:
            logger.error(f"Capture {capture_id} not found")
            return
        
        # Initialize progress tracking
        if hasattr(capture, 'orbslam_progress'):
            capture.orbslam_progress = 0
        if hasattr(capture, 'orbslam_stage'):
            capture.orbslam_stage = 'initialization'
        db.commit()
        
        # Process with ORB-SLAM3 (now includes progress tracking)
        trajectory = await orbslam_processor.process_video(front_lens_video, capture_id)
        
        if trajectory and trajectory.get('status') != 'skipped':
            # Real trajectory processing (when on Ubuntu server)
            capture.orbslam_status = 'completed'
            
            # Store trajectory data
            capture.orbslam_trajectory = json.dumps(trajectory) 
            capture.orbslam_keyframes = len(trajectory.get('keyframe_trajectory', []))
            
            # Use timezone-aware datetime from Python's standard library
            capture.orbslam_completed_at = datetime.now(timezone.utc)
            
            # Final progress update
            if hasattr(capture, 'orbslam_progress'):
                capture.orbslam_progress = 100
            if hasattr(capture, 'orbslam_stage'):
                capture.orbslam_stage = 'complete'
            
            # Store S3 URLs in database
            if trajectory.get('s3_files'):
                capture.trajectory_s3_urls = json.dumps(trajectory['s3_files'])
                capture.trajectory_files_uploaded_at = datetime.now(timezone.utc)
                
                # Store individual URLs for easy access
                s3_files = trajectory['s3_files']
                
                if 'keyframe_trajectory' in s3_files:
                    capture.trajectory_keyframe_s3_url = s3_files['keyframe_trajectory']['s3_url']
                if 'camera_trajectory' in s3_files:  # ADD THIS
                    capture.trajectory_camera_s3_url = s3_files['camera_trajectory']['s3_url']
                if 'trajectory_json' in s3_files:
                    capture.trajectory_json_s3_url = s3_files['trajectory_json']['s3_url']
                
                logger.info(f"S3 trajectory URLs saved to database for capture {capture_id}")
            
            # Calculate processing time
            if capture.orbslam_started_at:
                # Ensure start time is also timezone-aware for correct calculation
                start_time = capture.orbslam_started_at.replace(tzinfo=timezone.utc) if capture.orbslam_started_at.tzinfo is None else capture.orbslam_started_at
                processing_time = (capture.orbslam_completed_at - start_time).total_seconds()
                capture.orbslam_processing_time = processing_time
                logger.info(f"ORB-SLAM3 completed for capture {capture_id} in {processing_time:.2f}s")

            # Map trajectory to floor plan
            if capture.floor_plan_id and capture.scale_pixels_per_meter:
                logger.info(f"Mapping trajectory to floor plan for capture {capture_id}")
                try:
                    calibration_data = {
                        'start_point_x': capture.start_point_x,
                        'start_point_y': capture.start_point_y,
                        'scale_pixels_per_meter': capture.scale_pixels_per_meter,
                        'rotation_degrees_offset': capture.rotation_degrees_offset or 0
                    }
                    
                    mapped_trajectory = TrajectoryMapper.map_trajectory_to_floor_plan(
                        trajectory, calibration_data
                    )
                    
                    if mapped_trajectory:
                        floor_plan = db.query(FloorPlan).filter(FloorPlan.id == capture.floor_plan_id).first()
                        floor_plan_info = {
                            "id": floor_plan.id, "name": floor_plan.name, "s3_url": floor_plan.s3_url,
                            "width_pixels": floor_plan.width_pixels, "height_pixels": floor_plan.height_pixels
                        } if floor_plan else {}
                        
                        floor_plan_overlay = TrajectoryMapper.create_floor_plan_overlay_json(
                            mapped_trajectory, floor_plan_info
                        )
                        
                        capture.orbslam_floor_plan_trajectory = json.dumps(floor_plan_overlay)
                        stats = mapped_trajectory.get('statistics', {})
                        logger.info(f"Trajectory mapped to floor plan: {stats.get('total_points', 0)} points, {stats.get('total_distance_meters', 0):.2f}m")
                        
                    else:
                        logger.warning(f"Failed to map trajectory to floor plan for capture {capture_id}")
                        
                except Exception as mapping_error:
                    logger.error(f"Trajectory mapping error: {str(mapping_error)}")
            else:
                logger.warning(f"Missing calibration data for floor plan mapping (capture {capture_id})")
            
            capture.orbslam_error = None

        elif trajectory and trajectory.get('status') == 'skipped':
            # ORB-SLAM3 was skipped (local environment)
            logger.info(f"ORB-SLAM3 skipped for capture {capture_id} - {trajectory.get('reason', 'Unknown')}")
            capture.orbslam_status = 'skipped'
            capture.orbslam_error = trajectory.get('reason', 'ORB-SLAM3 not available')
            capture.orbslam_completed_at = datetime.now(timezone.utc)
            
        else:
            # ORB-SLAM3 failed to process
            capture.orbslam_status = 'failed'
            capture.orbslam_error = 'No trajectory data generated'
            capture.orbslam_completed_at = datetime.now(timezone.utc)
            
            # Set failed progress
            if hasattr(capture, 'orbslam_progress'):
                capture.orbslam_progress = 0
            if hasattr(capture, 'orbslam_stage'):
                capture.orbslam_stage = 'failed'
                
            logger.error(f"ORB-SLAM3 failed - no trajectory for capture {capture_id}")
            
        db.commit()
        
    except Exception as e:
        logger.error(f"ORB-SLAM3 background processing failed for capture {capture_id}: {str(e)}")
        
        try:
            capture = db.query(Capture).filter(Capture.id == capture_id).first()
            if capture:
                capture.orbslam_status = 'failed'
                capture.orbslam_error = str(e)
                capture.orbslam_completed_at = datetime.now(timezone.utc)
                
                # Set failed progress
                if hasattr(capture, 'orbslam_progress'):
                    capture.orbslam_progress = 0
                if hasattr(capture, 'orbslam_stage'):
                    capture.orbslam_stage = 'failed'
                    
                db.commit()
        except Exception as db_error:
            logger.error(f"Failed to update capture status after error: {str(db_error)}")
            
    finally:
        db.close()