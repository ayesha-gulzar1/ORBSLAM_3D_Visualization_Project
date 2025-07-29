from fastapi import APIRouter, Depends, HTTPException, UploadFile, File
from sqlalchemy.orm import Session
from typing import List, Optional
import os
import asyncio
# REMOVED: from api.stitching import _start_auto_stitching
from database import get_db
from tables import Capture, FloorPlan, ProjectFile, Project, StitchedVideo
from utils.s3_helpers import s3_manager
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


router = APIRouter(prefix="/captures", tags=["captures"])


# ============ NEW CAPTURE WORKFLOW ENDPOINTS ============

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



@router.post("/{capture_id}/upload-calibrated", response_model=FileUploadResponse)
async def upload_file_to_calibrated_capture(
    capture_id: int,
    file: UploadFile = File(...),
    current_user: dict = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """Upload files to a calibrated capture - Step 4 of MVP workflow with enhanced 500MB+ video handling."""
    start_time = time.time()
    user_id = current_user.get('user_id')
    logger.info(f"User {user_id} uploading file '{file.filename}' to calibrated capture {capture_id}")
    
    try:
        # Verify capture exists and is calibrated
        capture = db.query(Capture).filter(Capture.id == capture_id).first()
        if not capture:
            logger.warning(f"Capture {capture_id} not found for file upload")
            raise HTTPException(status_code=404, detail="Capture not found")

        # Allow uploads if calibrated OR already has files uploaded
        if capture.status not in ['calibrated', 'files_uploaded']:
            logger.warning(f"Capture {capture_id} is not calibrated (status: {capture.status})")
            raise HTTPException(
                status_code=400, 
                detail="Capture must be calibrated before uploading files"
            )

        # Validate file extension for Insta360 files only
        is_supported, file_category = settings.is_supported_file_extension(file.filename)
        if not is_supported:
            logger.warning(f"Unsupported file type '{file.filename}' upload attempt")
            raise HTTPException(
                status_code=400, 
                detail=f"Only Insta360 files are supported. Allowed extensions: {settings.insta360_photo_extensions + settings.insta360_video_extensions}"
            )

        logger.info(f"File '{file.filename}' validated as {file_category} type")

        # 🚀 FIXED: Enhanced file size detection and 500MB+ video handling
        file_size = await s3_manager.get_upload_file_size(file)
        file_size_mb = file_size / (1024 * 1024)
        
        logger.info(f"Detected file size: {file_size_mb:.2f}MB for {file.filename}")
        
        # 🔧 FIX: Determine if this is a large video file requiring special handling
        # The issue was that file_category should be "insta360_video", not just "video"
        is_large_video = (
            file_category == "insta360_video" and  # 🔧 FIXED: Check against the actual category returned
            file_size > 500 * 1024 * 1024  # 500MB threshold
        )
        
        # Log the decision process for debugging
        logger.info(f"File category: {file_category}, File size: {file_size_mb:.2f}MB, Is large video: {is_large_video}")
        
        if is_large_video:
            logger.info(f"Large video detected: {file.filename} ({file_size_mb:.2f}MB) - using optimized multipart upload")
            
            # Use enhanced multipart upload for large videos
            upload_info = await s3_manager.upload_large_video_to_capture(
                file, 
                capture.project_id, 
                capture_id, 
                file_category,
                file_size
            )
        else:
            # Use existing upload method for smaller files
            upload_method_reason = "small file" if file_size <= 500 * 1024 * 1024 else "not video"
            logger.info(f"Standard upload for file: {file.filename} ({file_size_mb:.2f}MB) - reason: {upload_method_reason}")
            upload_info = await s3_manager.upload_file_to_capture(
                file, 
                capture.project_id, 
                capture_id, 
                file_category
            )

        if not upload_info:
            logger.error(f"S3 upload failed for file '{file.filename}' to capture {capture_id}")
            raise HTTPException(status_code=500, detail="Failed to upload file")

        # Create file record in the database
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

        # 🔧 FIXED: Update video count and check for auto-stitching trigger
        video_count = db.query(ProjectFile).filter(
            ProjectFile.capture_id == capture_id,
            ProjectFile.file_type.like('%video%'),
            ProjectFile.file_name.like('%.insv')
        ).count()
        
        # Update capture with video count
        capture.video_count = video_count
        
        # 🔧 FIXED: More permissive auto-stitch trigger conditions
        auto_stitch_triggered = False
        should_trigger_stitching = (
            video_count >= 2 and 
            capture.auto_stitch_enabled and 
            capture.stitching_status in ['pending', 'ready']  # Allow both pending and ready
        )
        
        logger.info(f"Auto-stitch check: video_count={video_count}, auto_stitch_enabled={capture.auto_stitch_enabled}, stitching_status={capture.stitching_status}, should_trigger={should_trigger_stitching}")
        
        if should_trigger_stitching:
            logger.info(f"🚀 Auto-stitching triggered for capture {capture_id} with {video_count} videos")
            
            # Update status immediately
            capture.stitching_status = 'processing'
            capture.stitching_started_at = datetime.now()
            capture.stitching_progress = 0
            capture.stitching_error = None  # Clear any previous errors
            db.commit()  # Commit status change immediately
            
            # 🔧 FIXED: Import and use the auto-stitching function properly
            try:
                from api.stitching import get_auto_stitching_function
                auto_stitch_function = get_auto_stitching_function()
                
                # 🔧 FIXED: Use ensure_future for better task management
                task = asyncio.ensure_future(auto_stitch_function(capture_id, capture.project_id))
                auto_stitch_triggered = True
                logger.info(f"✅ Background auto-stitching task created for capture {capture_id}")
                
                # Optional: Add task callback for completion tracking
                def on_stitching_complete(task_result):
                    if task_result.exception():
                        logger.error(f"Auto-stitching task failed for capture {capture_id}: {task_result.exception()}")
                        # Update database with failure status
                        try:
                            db_session = next(get_db())
                            failed_capture = db_session.query(Capture).filter(Capture.id == capture_id).first()
                            if failed_capture:
                                failed_capture.stitching_status = 'failed'
                                failed_capture.stitching_error = str(task_result.exception())
                                db_session.commit()
                        except Exception as db_error:
                            logger.error(f"Failed to update capture status after stitching failure: {str(db_error)}")
                    else:
                        logger.info(f"✅ Auto-stitching task completed successfully for capture {capture_id}")
                
                task.add_done_callback(on_stitching_complete)
                
            except Exception as e:
                logger.error(f"❌ Failed to start auto-stitching task for capture {capture_id}: {str(e)}")
                capture.stitching_status = 'failed'
                capture.stitching_error = f"Failed to start stitching: {str(e)}"
                auto_stitch_triggered = False
                db.commit()
        else:
            if video_count >= 2:
                logger.info(f"Auto-stitching not triggered: auto_stitch_enabled={capture.auto_stitch_enabled}, stitching_status={capture.stitching_status}")
            else:
                logger.info(f"Insufficient videos for auto-stitching: {video_count}/2 required")
        
        # Update status only if it's still 'calibrated'
        if capture.status == 'calibrated':
            capture.status = 'files_uploaded'
        
        db.commit()
        logger.info(f"Updated capture {capture_id} status to 'files_uploaded' with {video_count} videos")

        total_elapsed = time.time() - start_time
        upload_method = "large_video_multipart" if is_large_video else "standard"
        
        logger.info(f"Successfully uploaded file '{file.filename}' ({file_size_mb:.2f}MB) to capture {capture_id} in {total_elapsed:.2f}s using {upload_method} method")
        
        # Add upload method info to response
        upload_info["upload_method"] = upload_method
        upload_info["is_large_video"] = is_large_video
        upload_info["video_count_after_upload"] = video_count
        upload_info["auto_stitch_triggered"] = auto_stitch_triggered
        
        return upload_info

    except HTTPException:
        raise
    except Exception as e:
        total_elapsed = time.time() - start_time
        logger.error(f"Unexpected error uploading file '{file.filename}' to capture {capture_id} after {total_elapsed:.2f}s: {str(e)}")
        raise HTTPException(status_code=500, detail=f"File upload failed: {str(e)}")

    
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

        # Get file count
        file_count = db.query(ProjectFile).filter(ProjectFile.capture_id == capture_id).count()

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
            "ready_for_processing": all(steps_completed.values())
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
            "ready_for_processing": True
        }

    except HTTPException:
        raise
    except Exception as e:
        db.rollback()
        logger.error(f"Error completing workflow for capture {capture_id}: {str(e)}")
        raise HTTPException(status_code=500, detail=f"Failed to complete workflow: {str(e)}")
    
    
    
@router.get("/floor-plan/{floor_plan_id}", response_model=Optional[CaptureResponse])
def get_capture_by_floor_plan(
    floor_plan_id: int,
    current_user: dict = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """Get the capture associated with a specific floor plan ID, or null if no capture exists."""
    user_id = current_user.get('user_id')
    logger.info(f"User {user_id} requesting capture for floor plan {floor_plan_id}")
    
    try:
        # Verify floor plan exists first
        floor_plan = db.query(FloorPlan).filter(FloorPlan.id == floor_plan_id).first()
        if not floor_plan:
            logger.warning(f"Floor plan {floor_plan_id} not found")
            raise HTTPException(status_code=404, detail="Floor plan not found")
        
        # Find capture associated with this floor plan
        capture = db.query(Capture).filter(Capture.floor_plan_id == floor_plan_id).first()
        
        if capture:
            logger.info(f"Found capture {capture.id} ('{capture.name}') associated with floor plan {floor_plan_id}")
            return capture
        else:
            logger.info(f"No capture found associated with floor plan {floor_plan_id}")
            return None
        
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error retrieving capture for floor plan {floor_plan_id}: {str(e)}")
        raise HTTPException(status_code=500, detail=f"Failed to retrieve capture: {str(e)}")