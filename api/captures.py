from fastapi import APIRouter, Depends, HTTPException, UploadFile, File
from sqlalchemy.orm import Session
from typing import List, Optional
import os
import asyncio
# REMOVED: from api.stitching import _start_auto_stitching
from database import get_db
from tables import Capture, FloorPlan, ProjectFile, Project, StitchedVideo
from utils.s3_helpers import enhanced_s3_manager as s3_manager  # 🚀 Use enhanced manager
from utils.auth_helpers import get_current_user
from utils.logger import logger
from utils.insta360_processor import insta360_processor
from settings import settings
from datetime import datetime
from models.projects import (
    CaptureCreate, CaptureResponse,FileResponse, FileUploadResponse,
    StitchingStatusResponse, StitchedVideoResponse, StitchingConfiguration
)
import time
import math
from models.floorplans import (
    StartPointRequest, CalibrationRequest, CalibrationResponse,
    CaptureInitializeResponse, CaptureStatusResponse
)
from utils.video_helpers import VideoHelper
from utils.orbslam_processor import ORBSLAMProcessor
import json
from database import get_db
from utils.orbslam_processor import orbslam_processor
from utils.trajectory_mapper import TrajectoryMapper


router = APIRouter(prefix="/captures", tags=["captures"])

# ============ GLOBAL PROGRESS TRACKING ============
upload_progress_cache = {}  # Store progress for active uploads

def create_progress_callback(capture_id: int, file_name: str):
    """Create a progress callback for tracking upload progress."""
    def progress_callback(percentage: float, message: str):
        upload_progress_cache[f"{capture_id}_{file_name}"] = {
            "percentage": percentage,
            "message": message,
            "timestamp": time.time()
        }
        logger.info(f"📊 UPLOAD PROGRESS [{capture_id}_{file_name}]: {percentage:.1f}% - {message}")
    
    return progress_callback

# ============ EXISTING WORKFLOW ENDPOINTS (unchanged) ============

@router.post("/initialize", response_model=CaptureInitializeResponse)
def initialize_capture(
    project_id: int,
    name: str,
    description: str = None,
    current_user: dict = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """Initialize a new capture workflow - Step 1 of MVP workflow."""
    user_id = current_user.get('user_id')
    logger.info(f"User {user_id} initializing capture '{name}' for project {project_id}")
    
    try:
        # Verify project exists
        project = db.query(Project).filter(Project.id == project_id).first()
        if not project:
            logger.warning(f"Project {project_id} not found for capture initialization")
            raise HTTPException(status_code=404, detail="Project not found")

        # Create capture with pending status
        db_capture = Capture(
            project_id=project_id,
            name=name,
            description=description,
            capture_date=datetime.now(),
            status='pending',
            # 🔧 NEW: Ensure stitching fields have proper defaults
            stitching_status='pending',
            stitching_progress=0,
            auto_stitch_enabled=True,
            video_count=0
        )

        db.add(db_capture)
        db.commit()
        db.refresh(db_capture)

        logger.info(f"Successfully initialized capture '{name}' (ID: {db_capture.id}) for project {project_id}")
        return CaptureInitializeResponse(
            id=db_capture.id,
            project_id=db_capture.project_id,
            name=db_capture.name,
            status=db_capture.status,
            created_at=db_capture.created_at
        )

    except HTTPException:
        raise
    except Exception as e:
        db.rollback()
        logger.error(f"Error initializing capture '{name}' for project {project_id}: {str(e)}")
        raise HTTPException(status_code=500, detail=f"Failed to initialize capture: {str(e)}")

@router.put("/{capture_id}/start-point")
def set_capture_start_point(
    capture_id: int,
    start_point: StartPointRequest,
    current_user: dict = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """Set the start point for a capture - Step 2 of MVP workflow."""
    user_id = current_user.get('user_id')
    logger.info(f"User {user_id} setting start point for capture {capture_id} on floor plan {start_point.floor_plan_id}")
    
    try:
        # Verify capture exists
        capture = db.query(Capture).filter(Capture.id == capture_id).first()
        if not capture:
            logger.warning(f"Capture {capture_id} not found for start point setting")
            raise HTTPException(status_code=404, detail="Capture not found")

        # Verify floor plan exists and belongs to same project
        floor_plan = db.query(FloorPlan).filter(FloorPlan.id == start_point.floor_plan_id).first()
        if not floor_plan:
            logger.warning(f"Floor plan {start_point.floor_plan_id} not found")
            raise HTTPException(status_code=404, detail="Floor plan not found")

        if floor_plan.project_id != capture.project_id:
            logger.warning(f"Floor plan {start_point.floor_plan_id} doesn't belong to project {capture.project_id}")
            raise HTTPException(status_code=400, detail="Floor plan doesn't belong to this project")

        # Update capture with start point and floor plan
        capture.floor_plan_id = start_point.floor_plan_id
        capture.start_point_x = start_point.start_point_x
        capture.start_point_y = start_point.start_point_y
        capture.status = 'start_point_set'

        db.commit()
        db.refresh(capture)

        logger.info(f"Successfully set start point for capture {capture_id}")
        return {
            "message": "Start point set successfully",
            "capture_id": capture_id,
            "floor_plan_id": start_point.floor_plan_id,
            "start_point": {
                "x": start_point.start_point_x,
                "y": start_point.start_point_y
            }
        }

    except HTTPException:
        raise
    except Exception as e:
        db.rollback()
        logger.error(f"Error setting start point for capture {capture_id}: {str(e)}")
        raise HTTPException(status_code=500, detail=f"Failed to set start point: {str(e)}")

@router.post("/{capture_id}/calibrate", response_model=CalibrationResponse)
def calibrate_capture(
    capture_id: int,
    calibration: CalibrationRequest,
    current_user: dict = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """Calibrate the capture with grid line - Step 3 of MVP workflow."""
    user_id = current_user.get('user_id')
    logger.info(f"User {user_id} calibrating capture {capture_id}")
    
    try:
        # Verify capture exists and has start point set
        capture = db.query(Capture).filter(Capture.id == capture_id).first()
        if not capture:
            logger.warning(f"Capture {capture_id} not found for calibration")
            raise HTTPException(status_code=404, detail="Capture not found")

        if not capture.floor_plan_id or capture.start_point_x is None:
            logger.warning(f"Capture {capture_id} doesn't have start point set")
            raise HTTPException(status_code=400, detail="Start point must be set before calibration")

        # Calculate grid line length in pixels
        pixel_distance = math.sqrt(
            (calibration.grid_point_2_x - calibration.grid_point_1_x) ** 2 +
            (calibration.grid_point_2_y - calibration.grid_point_1_y) ** 2
        )

        # Calculate scale (pixels per meter)
        if calibration.real_world_distance <= 0:
            raise HTTPException(status_code=400, detail="Real world distance must be greater than 0")

        scale_pixels_per_meter = pixel_distance / calibration.real_world_distance

        # Calculate rotation angle
        # Angle of the grid line relative to horizontal
        angle_radians = math.atan2(
            calibration.grid_point_2_y - calibration.grid_point_1_y,
            calibration.grid_point_2_x - calibration.grid_point_1_x
        )
        rotation_degrees = math.degrees(angle_radians)

        # Update capture with calibration data
        capture.scale_pixels_per_meter = scale_pixels_per_meter
        capture.rotation_degrees_offset = rotation_degrees
        capture.status = 'calibrated'

        db.commit()
        db.refresh(capture)

        logger.info(f"Successfully calibrated capture {capture_id} - Scale: {scale_pixels_per_meter:.2f} px/m, Rotation: {rotation_degrees:.2f}°")

        return CalibrationResponse(
            scale_pixels_per_meter=scale_pixels_per_meter,
            rotation_degrees_offset=rotation_degrees,
            grid_line_length_pixels=pixel_distance
        )

    except HTTPException:
        raise
    except Exception as e:
        db.rollback()
        logger.error(f"Error calibrating capture {capture_id}: {str(e)}")
        raise HTTPException(status_code=500, detail=f"Failed to calibrate capture: {str(e)}")

@router.get("/{capture_id}/status", response_model=CaptureStatusResponse)
def get_capture_status(
    capture_id: int,
    current_user: dict = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """Get detailed status of a capture including calibration data."""
    user_id = current_user.get('user_id')
    logger.info(f"User {user_id} requesting status for capture {capture_id}")
    
    try:
        capture = db.query(Capture).filter(Capture.id == capture_id).first()
        if not capture:
            logger.warning(f"Capture {capture_id} not found for status request")
            raise HTTPException(status_code=404, detail="Capture not found")

        logger.info(f"Retrieved status for capture {capture_id}: {capture.status}")
        return capture

    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error retrieving status for capture {capture_id}: {str(e)}")
        raise HTTPException(status_code=500, detail=f"Failed to retrieve capture status: {str(e)}")

@router.delete("/{capture_id}")
async def delete_capture(  
    capture_id: int,
    current_user: dict = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """Delete a capture and all associated files - removes from both database and S3."""
    user_id = current_user.get('user_id')
    logger.info(f"User {user_id} requesting deletion of capture {capture_id}")
    
    try:
        # Verify capture exists
        capture = db.query(Capture).filter(Capture.id == capture_id).first()
        if not capture:
            logger.warning(f"Capture {capture_id} not found for deletion")
            raise HTTPException(status_code=404, detail="Capture not found")

        # Get all files associated with this capture before deletion
        files = db.query(ProjectFile).filter(ProjectFile.capture_id == capture_id).all()
        
        # Track deletion statistics
        files_deleted = 0
        s3_deletion_errors = []
        
        # Delete files from S3 and database
        for file in files:
            try:
                # Delete from S3 (now with await since function is async)
                s3_deleted = await s3_manager.delete_file_by_s3_key(file.s3_key)  # ✅ Now has await
                if s3_deleted:
                    logger.info(f"Successfully deleted S3 file: {file.s3_key}")
                else:
                    logger.warning(f"Failed to delete S3 file: {file.s3_key}")
                    s3_deletion_errors.append(file.s3_key)
                
                # Delete from database regardless of S3 result
                db.delete(file)
                files_deleted += 1
                
            except Exception as e:
                logger.error(f"Error deleting file {file.s3_key}: {str(e)}")
                s3_deletion_errors.append(file.s3_key)
                # Still delete from database to maintain consistency
                db.delete(file)
                files_deleted += 1

        # Delete the capture record
        capture_name = capture.name
        capture_status = capture.status
        db.delete(capture)
        
        # Commit all deletions
        db.commit()
        
        # Prepare response with deletion summary
        response_data = {
            "message": f"Capture '{capture_name}' deleted successfully",
            "capture_id": capture_id,
            "capture_name": capture_name,
            "previous_status": capture_status,
            "files_deleted": files_deleted,
            "deleted_at": datetime.now().isoformat()
        }
        
        # Add warnings if there were S3 deletion errors
        if s3_deletion_errors:
            response_data["warnings"] = {
                "s3_deletion_errors": s3_deletion_errors,
                "message": f"{len(s3_deletion_errors)} files failed to delete from S3 but were removed from database"
            }
            logger.warning(f"Capture {capture_id} deleted with {len(s3_deletion_errors)} S3 deletion errors")
        
        logger.info(f"Successfully deleted capture {capture_id} ('{capture_name}') with {files_deleted} files")
        return response_data

    except HTTPException:
        raise
    except Exception as e:
        db.rollback()
        logger.error(f"Error deleting capture {capture_id}: {str(e)}")
        raise HTTPException(status_code=500, detail=f"Failed to delete capture: {str(e)}")


# ============ ENHANCED UPLOAD ENDPOINTS ============
@router.post("/{capture_id}/upload-calibrated", response_model=FileUploadResponse)
async def upload_file_to_calibrated_capture_enhanced(
    capture_id: int,
    file: UploadFile = File(...),
    current_user: dict = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """ENHANCED: Upload files with concurrent multipart and real-time progress tracking."""
    start_time = time.time()  # Start the timer to track total upload time
    user_id = current_user.get('user_id')
    
    if not file or not file.filename:
        raise HTTPException(status_code=400, detail="No file provided")
    
    # ENHANCED: File size detection and progress setup
    file_size = await s3_manager.get_upload_file_size(file)
    file_size_gb = file_size / (1024**3) if file_size > 0 else 0
    
    # Create progress callback for real-time tracking
    progress_callback = create_progress_callback(capture_id, file.filename)
    progress_callback(0, "Initializing upload...")
    
    logger.info(f"ENHANCED UPLOAD START: User {user_id} uploading '{file.filename}' ({file_size_gb:.2f}GB) to capture {capture_id}")
    
    try:
        # Existing validation (keep as is)
        capture = db.query(Capture).filter(Capture.id == capture_id).first()
        if not capture:
            raise HTTPException(status_code=404, detail="Capture not found")

        if capture.status not in ['calibrated', 'files_uploaded']:
            raise HTTPException(status_code=400, detail="Capture must be calibrated before uploading files")

        is_supported, file_category = settings.is_supported_file_extension(file.filename)
        if not is_supported:
            raise HTTPException(status_code=400, detail=f"Only Insta360 files are supported")

        logger.info(f"VALIDATION PASSED: {file.filename}")
        progress_callback(5, "Validation complete, starting upload...")

        # ENHANCED: Use new enhanced upload methods
        if file_size > 1024 * 1024 * 1024:  # If > 1GB
            logger.info(f"ENHANCED LARGE FILE UPLOAD: {file.filename}")
            upload_info = await s3_manager.upload_large_video_to_capture_enhanced(
                file, capture.project_id, capture_id, file_category, file_size, progress_callback
            )
        else:
            logger.info(f"ENHANCED STANDARD UPLOAD: {file.filename}")
            upload_info = await s3_manager.upload_file_to_capture_enhanced(
                file, capture.project_id, capture_id, file_category, progress_callback
            )

        if not upload_info:
            progress_callback(0, "Upload failed")
            logger.error(f"S3 UPLOAD FAILED: {file.filename}")
            raise HTTPException(status_code=500, detail="Failed to upload file to S3")

        progress_callback(95, "Creating database record...")
        logger.info(f"S3 UPLOAD SUCCESS: {file.filename} - Method: {upload_info.get('upload_method', 'unknown')}")

        # Database record creation
        try:
            logger.info(f"CREATING DB RECORD: {file.filename}")
            
            db_file = ProjectFile(
                project_id=capture.project_id,
                capture_id=capture_id,
                file_name=upload_info["original_filename"],
                file_type=upload_info["content_type"],
                file_size=upload_info["size"],
                s3_key=upload_info["s3_key"],
                s3_url=upload_info["s3_url"]
            )

            db.add(db_file)
            db.commit()
            db.refresh(db_file)
            
            logger.info(f"DB RECORD CREATED: File ID {db_file.id}")
            progress_callback(98, "Database record created...")
            
        except Exception as db_error:
            logger.error(f"DB RECORD FAILED: {str(db_error)}")
            progress_callback(0, "Database error")
            # Clean up S3 upload
            try:
                await s3_manager.delete_file_by_s3_key(upload_info["s3_key"])
            except:
                pass
            raise HTTPException(status_code=500, detail="Failed to save file record")

        # Update capture status
        logger.info(f"UPDATING CAPTURE STATUS")
        
        video_count = db.query(ProjectFile).filter(
            ProjectFile.capture_id == capture_id,
            ProjectFile.file_type.like('%video%'),
            ProjectFile.file_name.like('%.insv')
        ).count()
        
        capture.video_count = video_count
        
        if capture.status == 'calibrated':
            capture.status = 'files_uploaded'
        
        # Commit status change first
        db.commit()
        logger.info(f"CAPTURE UPDATED: Status={capture.status}, Videos={video_count}")

        # CORRECTED: Enhanced front lens video detection and ORB-SLAM3 processing
        front_lens_detection_result = None
        orbslam_trajectory = None

        try:
            # CRITICAL FIX: Validate the uploaded video for SLAM suitability
            validation = VideoHelper.validate_video_for_slam(file.filename)
            
            logger.info(f"VIDEO VALIDATION: {file.filename} -> {validation}")
            
            if validation['is_valid'] and validation['is_front_lens']:
                logger.info(f"VALID FRONT LENS VIDEO: {file.filename} for capture {capture_id}")
                
                # Get the front lens video info from database (the one we just uploaded)
                front_lens_video = VideoHelper.get_front_lens_video_immediate(capture_id, file.filename, db)
                
                if front_lens_video:
                    logger.info(f"Front lens video URL: {front_lens_video['s3_url']}")
                    
                    # AUTOMATICALLY TRIGGER ORB-SLAM3 PROCESSING IMMEDIATELY
                    logger.info(f"Starting immediate ORB-SLAM3 processing for validated front lens video in capture {capture_id}")
                    
                    # Update capture status to show ORB-SLAM processing started
                    capture.orbslam_status = 'processing'
                    capture.orbslam_started_at = datetime.now()
                    capture.front_lens_video_s3_key = front_lens_video['s3_key']
                    db.commit()
                    
                    # Process video with ORB-SLAM3 (async task)
                    asyncio.create_task(
                        process_orbslam_background(
                            front_lens_video, 
                            capture_id
                        )
                    )
                    
                    front_lens_detection_result = front_lens_video
                    logger.info(f"ORB-SLAM3 processing started for validated front lens video in capture {capture_id}")
                else:
                    logger.warning(f"Could not retrieve front lens video info from database for capture {capture_id}")
                    
            elif validation['lens_type'] == 'back':
                logger.info(f"BACK LENS VIDEO uploaded: {file.filename} - ORB-SLAM3 will NOT be triggered")
                logger.info(f"This is correct behavior - SLAM only processes front lens videos")
                
            elif not validation['is_valid']:
                logger.info(f"NON-SLAM VIDEO uploaded: {file.filename}")
                logger.info(f"Validation issues: {validation['issues']}")
                
            else:
                logger.info(f"UNKNOWN VIDEO TYPE uploaded: {file.filename} - ORB-SLAM3 not triggered")
                
        except Exception as validation_error:
            logger.error(f"VIDEO VALIDATION ERROR: {str(validation_error)}")

        # Auto-stitching logic (keep existing - still requires 2 videos)
        auto_stitch_triggered = False

        should_trigger_stitching = (
            video_count >= 2 and 
            capture.auto_stitch_enabled and 
            capture.stitching_status in ['pending', 'ready']
        )

        if should_trigger_stitching:
            logger.info(f"AUTO-STITCH TRIGGER: {video_count} videos ready")
            
            try:
                # Update stitching status
                capture.stitching_status = 'processing'
                capture.stitching_started_at = datetime.now()
                capture.stitching_progress = 0
                capture.stitching_error = None
                db.commit()
                
                # Use corrected stitching function
                from api.stitching import get_auto_stitching_function
                auto_stitch_function = get_auto_stitching_function()
                
                # Create task but don't await it
                asyncio.create_task(auto_stitch_function(capture_id, capture.project_id))
                auto_stitch_triggered = True
                
                logger.info(f"BACKGROUND STITCHING STARTED: Capture {capture_id}")
                
            except Exception as stitch_error:
                logger.error(f"AUTO-STITCH START FAILED: {str(stitch_error)}")
                capture.stitching_status = 'failed'
                capture.stitching_error = f"Failed to start: {str(stitch_error)}"
                db.commit()

        # Enhanced response with detailed metrics
        total_elapsed = time.time() - start_time  # Calculate total upload time
        upload_time_seconds = total_elapsed  # Total time for the upload
        average_speed_mbps = (file_size / (1024**2)) / upload_time_seconds if upload_time_seconds > 0 else 0

        progress_callback(100, "Upload completed successfully!")
        
        logger.info(f"ENHANCED UPLOAD COMPLETE: {file.filename} in {total_elapsed:.2f}s")
        
        # CORRECTED: Get proper validation results for response
        video_validation = VideoHelper.validate_video_for_slam(file.filename)
        is_current_file_front_lens = video_validation['is_front_lens']

        # SINGLE response data section (removed duplicates)
        response_data = {
            **upload_info,
            "upload_time_seconds": round(upload_time_seconds, 2),
            "average_speed_mbps": round(average_speed_mbps, 2),
            "video_count_after_upload": video_count,
            "auto_stitch_triggered": auto_stitch_triggered,
            "capture_status": capture.status,
            "total_processing_time_seconds": round(total_elapsed, 2),
            
            # CORRECTED: Front lens video detection results
            "is_front_lens_video": is_current_file_front_lens,
            "lens_type": video_validation['lens_type'],
            "video_validation": video_validation,
            "front_lens_video_detected": front_lens_detection_result is not None,
            "front_lens_video": front_lens_detection_result,
            "orbslam_triggered_immediately": front_lens_detection_result is not None,
            "has_two_videos": video_count >= 2,
            "ready_for_front_lens_processing": front_lens_detection_result is not None,
            
            # ORB-SLAM3 processing status
            "orbslam_processing_started": front_lens_detection_result is not None,
            "orbslam_status": capture.orbslam_status if hasattr(capture, 'orbslam_status') else 'pending',
            
            "performance_metrics": {
                "upload_method": upload_info.get("upload_method", "unknown"),
                "concurrent_parts": upload_info.get("concurrent_parts", 0),
                "chunk_size_mb": upload_info.get("chunk_size_mb", 0),
                "average_speed_mbps": round(average_speed_mbps, 2),
                "parts_uploaded": upload_info.get("parts_count", 0),
                "upload_efficiency": upload_info.get("upload_efficiency", "standard")
            }
        }
        
        return response_data

    except HTTPException:
        raise
    except Exception as e:
        total_elapsed = time.time() - start_time
        progress_callback(0, f"Upload failed: {str(e)}")
        logger.error(f"ENHANCED UPLOAD ERROR: {file.filename} after {total_elapsed:.2f}s - {str(e)}")
        raise HTTPException(status_code=500, detail=f"Upload failed: {str(e)}")
# ++++++++++++++++++++++++++++++++++++++++++++++++++++++=Monitor ORBSLAM3


@router.get("/{capture_id}/orbslam-status")
async def get_orbslam_status(capture_id: int, db: Session = Depends(get_db)):
    """Get ORB-SLAM3 status for monitoring."""
    
    capture = db.query(Capture).filter(Capture.id == capture_id).first()
    if not capture:
        raise HTTPException(status_code=404, detail="Capture not found")
    
    # Calculate processing time
    processing_time = None
    if capture.orbslam_started_at:
        end_time = capture.orbslam_completed_at or datetime.now()
        processing_time = (end_time - capture.orbslam_started_at).total_seconds()
    
    return {
        "capture_id": capture_id,
        "status": capture.orbslam_status,
        "started_at": capture.orbslam_started_at.isoformat() if capture.orbslam_started_at else None,
        "completed_at": capture.orbslam_completed_at.isoformat() if capture.orbslam_completed_at else None,
        "processing_time_seconds": round(processing_time, 2) if processing_time else None,
        "keyframes_detected": capture.orbslam_keyframes or 0,
        "has_trajectory": capture.orbslam_trajectory is not None,
        "error": capture.orbslam_error,
        "front_lens_video": capture.front_lens_video_s3_key,
        "is_running": capture.orbslam_status == 'processing'
    }

@router.get("/orbslam-monitor")
async def orbslam_monitor_all(db: Session = Depends(get_db)):
    """Monitor all ORB-SLAM3 processes."""
    
    captures = db.query(Capture).filter(
        Capture.orbslam_status.in_(['processing', 'completed', 'failed'])
    ).all()
    
    results = []
    for capture in captures:
        processing_time = None
        if capture.orbslam_started_at:
            end_time = capture.orbslam_completed_at or datetime.now()
            processing_time = (end_time - capture.orbslam_started_at).total_seconds()
        
        results.append({
            "capture_id": capture.id,
            "status": capture.orbslam_status,
            "processing_time": round(processing_time, 2) if processing_time else None,
            "keyframes": capture.orbslam_keyframes or 0,
            "started_at": capture.orbslam_started_at.isoformat() if capture.orbslam_started_at else None
        })
    
    return {"orbslam_processes": results}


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

@router.get("/{capture_id}/debug-info")
def debug_capture_info(capture_id: int, db: Session = Depends(get_db)):
    capture = db.query(Capture).filter(Capture.id == capture_id).first()
    files = db.query(ProjectFile).filter(ProjectFile.capture_id == capture_id).all()
    
    return {
        "capture": {
            "status": capture.status,
            "orbslam_status": capture.orbslam_status,
            "video_count": capture.video_count
        },
        "files": [{"name": f.file_name, "type": f.file_type} for f in files],
        "front_lens_detected": any(VideoHelper.is_front_lens_video(f.file_name) for f in files)
    }

# ============ EXISTING ENDPOINTS (unchanged) ============

@router.get("/{capture_id}/files", response_model=List[FileResponse])
def get_calibrated_capture_files(
    capture_id: int,
    current_user: dict = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """Get all files uploaded to a calibrated capture."""
    user_id = current_user.get('user_id')
    logger.info(f"User {user_id} requesting files for calibrated capture {capture_id}")
    
    try:
        # Verify capture exists and is calibrated or has files uploaded
        capture = db.query(Capture).filter(Capture.id == capture_id).first()
        if not capture:
            logger.warning(f"Capture {capture_id} not found for files request by user {user_id}")
            raise HTTPException(status_code=404, detail="Capture not found")

        if capture.status not in ['calibrated', 'files_uploaded', 'completed']:
            logger.warning(f"Capture {capture_id} is not in appropriate status for file retrieval (status: {capture.status})")
            raise HTTPException(status_code=400, detail="Capture must be calibrated or have files uploaded to retrieve files")

        # Get all files associated with this capture
        files = db.query(ProjectFile).filter(ProjectFile.capture_id == capture_id).all()
        
        logger.info(f"Retrieved {len(files)} files for calibrated capture {capture_id} ('{capture.name}')")
        return files
        
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error retrieving files for calibrated capture {capture_id}: {str(e)}")
        raise HTTPException(status_code=500, detail=f"Failed to retrieve files: {str(e)}")

# ============ WORKFLOW VALIDATION ENDPOINTS ============

@router.get("/{capture_id}/workflow-status")
def get_capture_workflow_status(
    capture_id: int,
    current_user: dict = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """Get comprehensive workflow status for a capture."""
    user_id = current_user.get('user_id')
    logger.info(f"User {user_id} requesting workflow status for capture {capture_id}")
    
    try:
        capture = db.query(Capture).filter(Capture.id == capture_id).first()
        if not capture:
            logger.warning(f"Capture {capture_id} not found for workflow status")
            raise HTTPException(status_code=404, detail="Capture not found")

        # Get floor plan info if set
        floor_plan = None
        if capture.floor_plan_id:
            floor_plan = db.query(FloorPlan).filter(FloorPlan.id == capture.floor_plan_id).first()

        # Get file count and upload progress
        file_count = db.query(ProjectFile).filter(ProjectFile.capture_id == capture_id).count()
        
        # 🚀 NEW: Check for active uploads
        active_uploads = []
        for key, progress_data in upload_progress_cache.items():
            if key.startswith(f"{capture_id}_") and progress_data["percentage"] < 100:
                file_name = key.split(f"{capture_id}_", 1)[1]
                active_uploads.append({
                    "file_name": file_name,
                    "progress_percentage": progress_data["percentage"],
                    "status_message": progress_data["message"]
                })

        # Determine workflow steps completed
        steps_completed = {
            "initialized": True,  # If capture exists, it's initialized
            "floor_plan_selected": capture.floor_plan_id is not None,
            "start_point_set": capture.start_point_x is not None and capture.start_point_y is not None,
            "calibrated": capture.scale_pixels_per_meter is not None,
            "files_uploaded": file_count > 0
        }

        # Calculate completion percentage
        total_steps = len(steps_completed)
        completed_steps = sum(steps_completed.values())
        completion_percentage = (completed_steps / total_steps) * 100

        # Determine next step
        next_step = None
        if not steps_completed["floor_plan_selected"]:
            next_step = "Select floor plan and set start point"
        elif not steps_completed["start_point_set"]:
            next_step = "Set start point on floor plan"
        elif not steps_completed["calibrated"]:
            next_step = "Calibrate with grid line measurement"
        elif not steps_completed["files_uploaded"]:
            next_step = "Upload Insta360 files"
        else:
            next_step = "Ready for processing"

        logger.info(f"Workflow status for capture {capture_id}: {completion_percentage:.0f}% complete")

        return {
            "capture_id": capture_id,
            "status": capture.status,
            "completion_percentage": completion_percentage,
            "steps_completed": steps_completed,
            "next_step": next_step,
            "floor_plan": {
                "id": floor_plan.id if floor_plan else None,
                "name": floor_plan.name if floor_plan else None,
                "s3_url": floor_plan.s3_url if floor_plan else None
            } if floor_plan else None,
            "start_point": {
                "x": capture.start_point_x,
                "y": capture.start_point_y
            } if capture.start_point_x is not None else None,
            "calibration": {
                "scale_pixels_per_meter": capture.scale_pixels_per_meter,
                "rotation_degrees_offset": capture.rotation_degrees_offset
            } if capture.scale_pixels_per_meter is not None else None,
            "file_count": file_count,
            "active_uploads": active_uploads,  # 🚀 NEW: Active upload tracking
            "ready_for_processing": all(steps_completed.values()) and len(active_uploads) == 0
        }

    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error getting workflow status for capture {capture_id}: {str(e)}")
        raise HTTPException(status_code=500, detail=f"Failed to get workflow status: {str(e)}")

@router.post("/{capture_id}/complete-workflow")
def complete_capture_workflow(
    capture_id: int,
    current_user: dict = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """Mark a capture workflow as complete and ready for processing."""
    user_id = current_user.get('user_id')
    logger.info(f"User {user_id} completing workflow for capture {capture_id}")
    
    try:
        capture = db.query(Capture).filter(Capture.id == capture_id).first()
        if not capture:
            logger.warning(f"Capture {capture_id} not found for workflow completion")
            raise HTTPException(status_code=404, detail="Capture not found")

        # 🚀 NEW: Check for active uploads
        active_uploads = [key for key in upload_progress_cache.keys() 
                         if key.startswith(f"{capture_id}_") and upload_progress_cache[key]["percentage"] < 100]
        
        if active_uploads:
            raise HTTPException(
                status_code=400, 
                detail=f"Cannot complete workflow while uploads are in progress: {[key.split('_', 1)[1] for key in active_uploads]}"
            )

        # Validate all workflow steps are completed
        if not capture.floor_plan_id:
            raise HTTPException(status_code=400, detail="Floor plan must be selected")
        
        if capture.start_point_x is None or capture.start_point_y is None:
            raise HTTPException(status_code=400, detail="Start point must be set")
        
        if capture.scale_pixels_per_meter is None:
            raise HTTPException(status_code=400, detail="Capture must be calibrated")

        # Check if files are uploaded
        file_count = db.query(ProjectFile).filter(ProjectFile.capture_id == capture_id).count()
        if file_count == 0:
            raise HTTPException(status_code=400, detail="At least one file must be uploaded")

        # Update status to ready for processing
        capture.status = 'ready_for_processing'
        db.commit()

        logger.info(f"Successfully completed workflow for capture {capture_id}")

        return {
            "message": "Capture workflow completed successfully",
            "capture_id": capture_id,
            "status": "ready_for_processing",
            "ready_for_processing": True,
            "files_uploaded": file_count,
            "enhanced_features_used": True
        }

    except HTTPException:
        raise
    except Exception as e:
        db.rollback()
        logger.error(f"Error completing workflow for capture {capture_id}: {str(e)}")
        raise HTTPException(status_code=500, detail=f"Failed to complete workflow: {str(e)}")

@router.get("/floor-plan/{floor_plan_id}", response_model=List[CaptureResponse])
def get_captures_by_floor_plan(
    floor_plan_id: int,
    current_user: dict = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """Get all captures associated with a specific floor plan ID."""
    user_id = current_user.get('user_id')
    logger.info(f"User {user_id} requesting captures for floor plan {floor_plan_id}")
    
    try:
        # Verify floor plan exists first
        floor_plan = db.query(FloorPlan).filter(FloorPlan.id == floor_plan_id).first()
        if not floor_plan:
            logger.warning(f"Floor plan {floor_plan_id} not found")
            raise HTTPException(status_code=404, detail="Floor plan not found")
        
        # Find all captures associated with this floor plan
        captures = db.query(Capture).filter(Capture.floor_plan_id == floor_plan_id).all()
        
        if captures:
            logger.info(f"Found {len(captures)} captures associated with floor plan {floor_plan_id}")
            return captures
        else:
            logger.info(f"No captures found associated with floor plan {floor_plan_id}")
            return []
        
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error retrieving captures for floor plan {floor_plan_id}: {str(e)}")
        raise HTTPException(status_code=500, detail=f"Failed to retrieve captures: {str(e)}")


async def process_orbslam_background(front_lens_video: dict, capture_id: int):
    """Enhanced background task to process ORB-SLAM3 and map to floor plan with S3 storage."""
    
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
        
        # Process with ORB-SLAM3
        trajectory = await orbslam_processor.process_video(front_lens_video, capture_id)
        
        if trajectory and trajectory.get('status') != 'skipped':
            # Real trajectory processing (when on Ubuntu server)
            capture.orbslam_status = 'completed'
            
            # 🔻 CHANGED: The key from the processor is now 'keyframe_trajectory'
            capture.orbslam_trajectory = json.dumps(trajectory) 
            capture.orbslam_keyframes = len(trajectory.get('keyframe_trajectory', []))
            
            # Use timezone-aware datetime from Python's standard library
            capture.orbslam_completed_at = datetime.now(timezone.utc)
            
            # Store S3 URLs in database
            if trajectory.get('s3_files'):
                capture.trajectory_s3_urls = json.dumps(trajectory['s3_files'])
                capture.trajectory_files_uploaded_at = datetime.now(timezone.utc)
                
                # Store individual URLs for easy access
                s3_files = trajectory['s3_files']
                
                # 🔻 REMOVED: No longer saving the camera_trajectory_s3_url
                # if 'camera_trajectory' in s3_files:
                #     capture.trajectory_camera_s3_url = s3_files['camera_trajectory']['s3_url']

                if 'keyframe_trajectory' in s3_files:
                    capture.trajectory_keyframe_s3_url = s3_files['keyframe_trajectory']['s3_url']
                if 'trajectory_json' in s3_files:
                    capture.trajectory_json_s3_url = s3_files['trajectory_json']['s3_url']
                
                logger.info(f"S3 trajectory URLs saved to database for capture {capture_id}")
                
                # Log the public URLs
                for file_type, file_info in s3_files.items():
                    logger.info(f"{file_type}: {file_info['s3_url']}")
            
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
                db.commit()
        except Exception as db_error:
            logger.error(f"Failed to update capture status after error: {str(db_error)}")
            
    finally:
        db.close()