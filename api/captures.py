from fastapi import APIRouter, Depends, HTTPException, UploadFile, File
from sqlalchemy.orm import Session
from typing import List, Optional
from database import get_db
from tables import Capture, ProjectFile, Project
from utils.s3_helpers import s3_manager
from utils.auth_helpers import get_current_user
from utils.logger import logger
from datetime import datetime
from models.projects import (
    CaptureCreate, CaptureResponse, CaptureUpdate,
    FileResponse, FileUploadResponse, DirectoryResponse
)
import time

router = APIRouter(prefix="/captures", tags=["captures"])

# ============ GLOBAL CAPTURE ENDPOINTS ============

@router.get("/")
def get_recent_captures(
    limit: int = 10,
    current_user: dict = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """Get recent captures across all projects."""
    start_time = time.time()
    user_id = current_user.get('user_id', 'unknown')
    logger.info(f"User {user_id} requesting recent captures (limit: {limit})")
    
    try:
        captures = db.query(Capture).order_by(Capture.created_at.desc()).limit(limit).all()
        logger.info(f"Retrieved {len(captures)} captures from database")
        
        result = []
        for capture in captures:
            # Get file counts for each capture - Only Insta360 files
            files = db.query(ProjectFile).filter(ProjectFile.capture_id == capture.id).all()
            image_count = len([f for f in files if f.file_name.lower().endswith('.insp')])
            video_count = len([f for f in files if f.file_name.lower().endswith('.insv')])
            
            # Get project info
            project = db.query(Project).filter(Project.id == capture.project_id).first()
            
            result.append({
                "capture": capture,
                "project_name": project.name if project else "Unknown",
                "image_count": image_count,
                "video_count": video_count,
                "total_files": len(files)
            })
        
        elapsed_time = time.time() - start_time
        logger.info(f"Successfully retrieved recent captures for user {user_id} in {elapsed_time:.2f}s")
        return result
        
    except Exception as e:
        elapsed_time = time.time() - start_time
        logger.error(f"Error retrieving recent captures for user {user_id} after {elapsed_time:.2f}s: {str(e)}")
        raise HTTPException(status_code=500, detail=f"Failed to retrieve captures: {str(e)}")

@router.get("/{capture_id}", response_model=CaptureResponse)
def get_capture_by_id(
    capture_id: int,
    current_user: dict = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """Get a capture by its ID."""
    user_id = current_user.get('user_id', 'unknown')
    logger.info(f"User {user_id} requesting capture {capture_id}")
    
    try:
        capture = db.query(Capture).filter(Capture.id == capture_id).first()
        if not capture:
            logger.warning(f"Capture {capture_id} not found for user {user_id}")
            raise HTTPException(status_code=404, detail="Capture not found")
        
        logger.info(f"Successfully retrieved capture {capture_id} for user {user_id}")
        return capture
        
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error retrieving capture {capture_id} for user {user_id}: {str(e)}")
        raise HTTPException(status_code=500, detail=f"Failed to retrieve capture: {str(e)}")

@router.get("/{capture_id}/summary")
def get_capture_summary(
    capture_id: int,
    current_user: dict = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """Get detailed capture summary with file breakdown."""
    start_time = time.time()
    user_id = current_user.get('user_id', 'unknown')
    logger.info(f"User {user_id} requesting capture summary for capture {capture_id}")
    
    try:
        capture = db.query(Capture).filter(Capture.id == capture_id).first()
        if not capture:
            logger.warning(f"Capture {capture_id} not found for summary request by user {user_id}")
            raise HTTPException(status_code=404, detail="Capture not found")
        
        # Get all files for this capture
        files = db.query(ProjectFile).filter(ProjectFile.capture_id == capture_id).all()
        logger.info(f"Found {len(files)} files for capture {capture_id}")
        
        # Separate by type - Only Insta360 files
        images = [f for f in files if f.file_name.lower().endswith('.insp')]
        videos = [f for f in files if f.file_name.lower().endswith('.insv')]
        
        # Calculate total size
        total_size = sum(f.file_size for f in files)
        
        elapsed_time = time.time() - start_time
        logger.info(f"Generated capture summary for {capture_id} - {len(images)} images, {len(videos)} videos, {total_size/(1024*1024):.2f}MB total - in {elapsed_time:.2f}s")
        
        return {
            "capture": capture,
            "summary": {
                "total_files": len(files),
                "image_count": len(images),
                "video_count": len(videos),
                "total_size_bytes": total_size,
                "total_size_mb": round(total_size / (1024 * 1024), 2)
            },
            "recent_images": images[:6],  # First 6 images for preview
            "recent_videos": videos[:3]   # First 3 videos for preview
        }
        
    except HTTPException:
        raise
    except Exception as e:
        elapsed_time = time.time() - start_time
        logger.error(f"Error generating capture summary for {capture_id} after {elapsed_time:.2f}s: {str(e)}")
        raise HTTPException(status_code=500, detail=f"Failed to generate capture summary: {str(e)}")

@router.put("/{capture_id}", response_model=CaptureResponse)
def update_capture_by_id(
    capture_id: int,
    capture_update: CaptureUpdate,
    current_user: dict = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """Update a capture by its ID."""
    user_id = current_user.get('user_id', 'unknown')
    update_data = capture_update.dict(exclude_unset=True)
    logger.info(f"User {user_id} updating capture {capture_id} with data: {update_data}")
    
    try:
        capture = db.query(Capture).filter(Capture.id == capture_id).first()
        if not capture:
            logger.warning(f"Capture {capture_id} not found for update by user {user_id}")
            raise HTTPException(status_code=404, detail="Capture not found")
        
        # Log the original values for audit trail
        original_data = {field: getattr(capture, field) for field in update_data.keys()}
        logger.info(f"Original capture {capture_id} data: {original_data}")
        
        # Update only provided fields
        for field, value in update_data.items():
            setattr(capture, field, value)
        
        db.commit()
        db.refresh(capture)
        
        logger.info(f"Successfully updated capture {capture_id} by user {user_id}")
        return capture
        
    except HTTPException:
        raise
    except Exception as e:
        db.rollback()
        logger.error(f"Error updating capture {capture_id} by user {user_id}: {str(e)}")
        raise HTTPException(status_code=500, detail=f"Failed to update capture: {str(e)}")



@router.delete("/{capture_id}", status_code=204)
async def delete_capture_by_id(
    capture_id: int,
    current_user: dict = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """
    Delete a capture and cascade delete all related data:
    - All files associated with this capture
    - All S3 objects under captures/{capture_id}/
    - All database records (files, capture)
    
    This operation is transactional and will rollback on any failure.
    """
    # Verify capture exists
    capture = db.query(Capture).filter(Capture.id == capture_id).first()
    if not capture:
        raise HTTPException(status_code=404, detail="Capture not found")
    
    logger.info(f"Starting cascade delete for capture {capture_id} by user {current_user.get('user_id', 'unknown')}")
    
    try:
        # Start database transaction
        db.begin()
        
        # Step 1: Get all files for this capture (for S3 cleanup)
        files_to_delete = db.query(ProjectFile).filter(ProjectFile.capture_id == capture_id).all()
        s3_keys_to_delete = [f.s3_key for f in files_to_delete if f.s3_key]
        
        logger.info(f"Capture {capture_id}: Found {len(files_to_delete)} files to delete")
        
        # Step 2: Delete from database
        # Delete files first (they reference the capture)
        db.query(ProjectFile).filter(ProjectFile.capture_id == capture_id).delete()
        
        # Delete capture
        db.delete(capture)
        
        # Flush to ensure DB operations succeed before S3 cleanup
        db.flush()
        
        # Step 3: Clean up S3 objects
        try:
            # Delete individual files
            if s3_keys_to_delete:
                await s3_manager.delete_multiple_objects(s3_keys_to_delete)
                logger.info(f"Deleted {len(s3_keys_to_delete)} individual S3 objects")
            
            # Delete capture directory structure
            await s3_manager.delete_capture_directory(capture_id)
            logger.info(f"Deleted S3 directory structure for capture {capture_id}")
            
        except Exception as s3_error:
            logger.error(f"S3 cleanup failed for capture {capture_id}: {str(s3_error)}")
            # Rollback database changes
            db.rollback()
            raise HTTPException(
                status_code=500, 
                detail=f"Failed to delete S3 objects: {str(s3_error)}"
            )
        
        # Step 4: Commit database transaction
        db.commit()
        logger.info(f"Successfully deleted capture {capture_id}")
        
        # Return 204 No Content (no response body)
        return None
        
    except HTTPException:
        # Re-raise HTTP exceptions as-is
        raise
    except Exception as e:
        logger.error(f"Unexpected error deleting capture {capture_id}: {str(e)}")
        db.rollback()
        raise HTTPException(
            status_code=500, 
            detail=f"Failed to delete capture: {str(e)}"
        )


@router.post("/{capture_id}/upload", response_model=FileUploadResponse)
async def upload_file_to_capture(
    capture_id: int,
    file: UploadFile = File(...),
    current_user: dict = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """Upload a file to a specific capture."""
    start_time = time.time()
    user_id = current_user.get('user_id', 'unknown')
    logger.info(f"User {user_id} uploading file '{file.filename}' to capture {capture_id}")
    
    try:
        # Verify capture exists
        capture = db.query(Capture).filter(Capture.id == capture_id).first()
        if not capture:
            logger.warning(f"Capture {capture_id} not found for file upload by user {user_id}")
            raise HTTPException(status_code=404, detail="Capture not found")

        # Validate file extension for Insta360 files only
        from settings import settings
        is_supported, file_category = settings.is_supported_file_extension(file.filename)
        if not is_supported:
            logger.warning(f"Unsupported file type '{file.filename}' upload attempt by user {user_id}")
            raise HTTPException(
                status_code=400, 
                detail=f"Only Insta360 files are supported. Allowed extensions: {settings.insta360_photo_extensions + settings.insta360_video_extensions}"
            )

        logger.info(f"File '{file.filename}' validated as {file_category} type")

        # Get the file size
        file_size = 0
        if hasattr(file, 'size') and file.size:
            file_size = file.size
        else:
            # Estimate size by seeking to end
            current_pos = file.file.tell() if hasattr(file.file, 'tell') else 0
            try:
                await file.seek(0, 2)  # Seek to end
                file_size = file.file.tell() if hasattr(file.file, 'tell') else 0
                await file.seek(current_pos)  # Reset to original position
            except:
                pass

        logger.info(f"File size detected: {file_size / (1024*1024):.2f}MB")

        # Validate file size early
        if file_size > 0 and file_size > settings.max_file_size:
            logger.warning(f"File size exceeded: {file_size / (1024*1024*1024):.2f}GB > {settings.max_file_size / (1024*1024*1024):.2f}GB")
            raise HTTPException(
                status_code=413, 
                detail=f"File size ({file_size / (1024*1024*1024):.2f}GB) exceeds maximum allowed size of {settings.max_file_size / (1024*1024*1024):.2f}GB"
            )

        # Use the proper upload method that includes timing metrics
        logger.info(f"Starting S3 upload for file '{file.filename}' to capture {capture_id}")
        upload_start_time = time.time()
        upload_info = await s3_manager.upload_file_to_capture(file, capture.project_id, capture_id, file_category)
        upload_elapsed = time.time() - upload_start_time

        if not upload_info:
            logger.error(f"S3 upload failed for file '{file.filename}' to capture {capture_id}")
            raise HTTPException(status_code=500, detail="Failed to upload file")

        logger.info(f"S3 upload completed in {upload_elapsed:.2f}s for file '{file.filename}'")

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

        try:
            db.add(db_file)
            db.commit()
            db.refresh(db_file)
            
            total_elapsed = time.time() - start_time
            logger.info(f"Successfully uploaded file '{file.filename}' to capture {capture_id} in {total_elapsed:.2f}s total (S3: {upload_elapsed:.2f}s)")
            return upload_info  # Return upload info with performance metrics
            
        except Exception as e:
            logger.error(f"Database error saving file metadata for '{file.filename}': {str(e)}")
            raise HTTPException(status_code=500, detail=f"Failed to save file metadata: {str(e)}")
            
    except HTTPException:
        raise
    except Exception as e:
        total_elapsed = time.time() - start_time
        logger.error(f"Unexpected error uploading file '{file.filename}' to capture {capture_id} after {total_elapsed:.2f}s: {str(e)}")
        raise HTTPException(status_code=500, detail=f"File upload failed: {str(e)}")
@router.get("/{capture_id}/files", response_model=List[FileResponse])
def get_capture_files(
    capture_id: int,
    current_user: dict = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """Get all files for a specific capture."""
    user_id = current_user.get('user_id', 'unknown')
    logger.info(f"User {user_id} requesting files for capture {capture_id}")
    
    try:
        capture = db.query(Capture).filter(Capture.id == capture_id).first()
        if not capture:
            logger.warning(f"Capture {capture_id} not found for files request by user {user_id}")
            raise HTTPException(status_code=404, detail="Capture not found")
        
        files = db.query(ProjectFile).filter(ProjectFile.capture_id == capture_id).all()
        logger.info(f"Retrieved {len(files)} files for capture {capture_id}")
        return files
        
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error retrieving files for capture {capture_id}: {str(e)}")
        raise HTTPException(status_code=500, detail=f"Failed to retrieve files: {str(e)}")
# Add this to your captures.py to improve file type detection

@router.get("/{capture_id}/files/images", response_model=List[FileResponse])
def get_capture_images(
    capture_id: int,
    current_user: dict = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """Get all Insta360 photo files (.insp) for a specific capture."""
    user_id = current_user.get('user_id', 'unknown')
    logger.info(f"User {user_id} requesting image files for capture {capture_id}")
    
    try:
        capture = db.query(Capture).filter(Capture.id == capture_id).first()
        if not capture:
            logger.warning(f"Capture {capture_id} not found for images request by user {user_id}")
            raise HTTPException(status_code=404, detail="Capture not found")
        
        # Only Insta360 photo files (.insp)
        files = db.query(ProjectFile).filter(
            ProjectFile.capture_id == capture_id
        ).all()
        
        # Filter to include only .insp files
        image_files = [f for f in files if f.file_name.lower().endswith('.insp')]
        
        logger.info(f"Retrieved {len(image_files)} image files out of {len(files)} total files for capture {capture_id}")
        return image_files
        
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error retrieving image files for capture {capture_id}: {str(e)}")
        raise HTTPException(status_code=500, detail=f"Failed to retrieve image files: {str(e)}")

@router.get("/{capture_id}/files/videos", response_model=List[FileResponse])
def get_capture_videos(
    capture_id: int,
    current_user: dict = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """Get all Insta360 video files (.insv) for a specific capture."""
    user_id = current_user.get('user_id', 'unknown')
    logger.info(f"User {user_id} requesting video files for capture {capture_id}")
    
    try:
        capture = db.query(Capture).filter(Capture.id == capture_id).first()
        if not capture:
            logger.warning(f"Capture {capture_id} not found for videos request by user {user_id}")
            raise HTTPException(status_code=404, detail="Capture not found")
        
        # Only Insta360 video files (.insv)
        files = db.query(ProjectFile).filter(
            ProjectFile.capture_id == capture_id
        ).all()
        
        # Filter to include only .insv files
        video_files = [f for f in files if f.file_name.lower().endswith('.insv')]
        
        logger.info(f"Retrieved {len(video_files)} video files out of {len(files)} total files for capture {capture_id}")
        return video_files
        
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error retrieving video files for capture {capture_id}: {str(e)}")
        raise HTTPException(status_code=500, detail=f"Failed to retrieve video files: {str(e)}")



@router.delete("/{capture_id}/files/{file_id}", status_code=204)
async def delete_capture_file(
    capture_id: int,
    file_id: int,
    current_user: dict = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """Delete a specific file from a capture - includes S3 cleanup."""
    file_record = db.query(ProjectFile).filter(
        ProjectFile.id == file_id,
        ProjectFile.capture_id == capture_id
    ).first()
    
    if not file_record:
        raise HTTPException(status_code=404, detail="File not found")
    
    logger.info(f"Deleting file {file_id} from capture {capture_id}")
    
    try:
        # Start transaction
        db.begin()
        
        # Store S3 key before deleting from DB
        s3_key = file_record.s3_key
        
        # Delete from database
        db.delete(file_record)
        db.flush()
        
        # Delete from S3 if key exists
        if s3_key:
            try:
                await s3_manager.delete_file_by_s3_key(s3_key)
                logger.info(f"Deleted S3 object: {s3_key}")
            except Exception as s3_error:
                logger.error(f"S3 delete failed for {s3_key}: {str(s3_error)}")
                db.rollback()
                raise HTTPException(
                    status_code=500,
                    detail=f"Failed to delete file from S3: {str(s3_error)}"
                )
        
        # Commit transaction
        db.commit()
        logger.info(f"Successfully deleted file {file_id}")
        
        return None
        
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error deleting file {file_id}: {str(e)}")
        db.rollback()
        raise HTTPException(status_code=500, detail=f"Failed to delete file: {str(e)}")


# ============ CAPTURE STATISTICS ============
# Update your capture stats logic to handle Insta360 files

@router.get("/{capture_id}/stats")
def get_capture_stats(
    capture_id: int,
    current_user: dict = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """Get statistics for a capture (file counts, total size, etc.)."""
    start_time = time.time()
    user_id = current_user.get('user_id', 'unknown')
    logger.info(f"User {user_id} requesting statistics for capture {capture_id}")
    
    try:
        capture = db.query(Capture).filter(Capture.id == capture_id).first()
        if not capture:
            logger.warning(f"Capture {capture_id} not found for stats request by user {user_id}")
            raise HTTPException(status_code=404, detail="Capture not found")
        
        # Get file statistics
        files = db.query(ProjectFile).filter(ProjectFile.capture_id == capture_id).all()
        
        total_files = len(files)
        total_size = sum(file.file_size for file in files)
        
        # Count only Insta360 files
        image_files = [f for f in files if f.file_name.lower().endswith('.insp')]
        video_files = [f for f in files if f.file_name.lower().endswith('.insv')]
        
        elapsed_time = time.time() - start_time
        logger.info(f"Generated stats for capture {capture_id}: {len(image_files)} images, {len(video_files)} videos, {total_size/(1024*1024):.2f}MB total - in {elapsed_time:.2f}s")
        
        return {
            "capture_id": capture_id,
            "capture_name": capture.name,
            "total_files": total_files,
            "total_size_bytes": total_size,
            "total_size_mb": round(total_size / (1024 * 1024), 2),
            "insta360_photo_count": len(image_files),
            "insta360_video_count": len(video_files),
            "created_at": capture.created_at,
            "last_updated": capture.updated_at
        }
        
    except HTTPException:
        raise
    except Exception as e:
        elapsed_time = time.time() - start_time
        logger.error(f"Error generating stats for capture {capture_id} after {elapsed_time:.2f}s: {str(e)}")
        raise HTTPException(status_code=500, detail=f"Failed to generate capture statistics: {str(e)}")