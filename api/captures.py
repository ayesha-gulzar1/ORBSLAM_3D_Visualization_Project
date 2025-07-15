from fastapi import APIRouter, Depends, HTTPException, UploadFile, File
from sqlalchemy.orm import Session
from typing import List, Optional
from database import get_db
from tables import Capture, ProjectFile, Project
from utils.s3_helpers import s3_manager
from utils.auth_helpers import get_current_user
from datetime import datetime
from models.projects import (
    CaptureCreate, CaptureResponse, CaptureUpdate,
    FileResponse, FileUploadResponse, DirectoryResponse
)

router = APIRouter(prefix="/captures", tags=["captures"])

# ============ GLOBAL CAPTURE ENDPOINTS ============

@router.get("/")
def get_recent_captures(
    limit: int = 10,
    current_user: dict = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """Get recent captures across all projects."""
    captures = db.query(Capture).order_by(Capture.created_at.desc()).limit(limit).all()
    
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
    
    return result

@router.get("/{capture_id}", response_model=CaptureResponse)
def get_capture_by_id(
    capture_id: int,
    current_user: dict = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """Get a capture by its ID."""
    capture = db.query(Capture).filter(Capture.id == capture_id).first()
    if not capture:
        raise HTTPException(status_code=404, detail="Capture not found")
    return capture

@router.get("/{capture_id}/summary")
def get_capture_summary(
    capture_id: int,
    current_user: dict = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """Get detailed capture summary with file breakdown."""
    capture = db.query(Capture).filter(Capture.id == capture_id).first()
    if not capture:
        raise HTTPException(status_code=404, detail="Capture not found")
    
    # Get all files for this capture
    files = db.query(ProjectFile).filter(ProjectFile.capture_id == capture_id).all()
    
    # Separate by type - Only Insta360 files
    images = [f for f in files if f.file_name.lower().endswith('.insp')]
    videos = [f for f in files if f.file_name.lower().endswith('.insv')]
    
    # Calculate total size
    total_size = sum(f.file_size for f in files)
    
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

@router.put("/{capture_id}", response_model=CaptureResponse)
def update_capture_by_id(
    capture_id: int,
    capture_update: CaptureUpdate,
    current_user: dict = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """Update a capture by its ID."""
    capture = db.query(Capture).filter(Capture.id == capture_id).first()
    if not capture:
        raise HTTPException(status_code=404, detail="Capture not found")
    
    # Update only provided fields
    update_data = capture_update.dict(exclude_unset=True)
    for field, value in update_data.items():
        setattr(capture, field, value)
    
    db.commit()
    db.refresh(capture)
    return capture

@router.delete("/{capture_id}")
def delete_capture_by_id(
    capture_id: int,
    current_user: dict = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """Delete a capture and all its files."""
    capture = db.query(Capture).filter(Capture.id == capture_id).first()
    if not capture:
        raise HTTPException(status_code=404, detail="Capture not found")
    
    db.delete(capture)
    db.commit()
    return {"message": "Capture deleted successfully"}

# ============ FILE MANAGEMENT FOR CAPTURES ============

@router.post("/{capture_id}/upload", response_model=FileUploadResponse)
async def upload_file_to_capture(
    capture_id: int,
    file: UploadFile = File(...),
    current_user: dict = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """Upload a file to a specific capture."""
    # Verify capture exists
    capture = db.query(Capture).filter(Capture.id == capture_id).first()
    if not capture:
        raise HTTPException(status_code=404, detail="Capture not found")

    # Validate file extension for Insta360 files only
    from settings import settings
    is_supported, file_category = settings.is_supported_file_extension(file.filename)
    if not is_supported:
        raise HTTPException(
            status_code=400, 
            detail=f"Only Insta360 files are supported. Allowed extensions: {settings.insta360_photo_extensions + settings.insta360_video_extensions}"
        )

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

    # Validate file size early
    if file_size > 0 and file_size > settings.max_file_size:
        raise HTTPException(
            status_code=413, 
            detail=f"File size ({file_size / (1024*1024*1024):.2f}GB) exceeds maximum allowed size of {settings.max_file_size / (1024*1024*1024):.2f}GB"
        )

    # Decide whether to use multipart or standard upload
    if file_size > 100 * 1024 * 1024:  # 100MB threshold for multipart
        # Multipart upload for large files
        upload_info = await s3_manager.upload_file_object_multipart(
            await file.read(), f"{capture.project_id}/{capture_id}/{file.filename}", file.content_type, file.filename
        )
    else:
        # Standard upload for smaller files
        upload_info = await s3_manager.upload_file_streaming(file, f"{capture.project_id}/{capture_id}/{file.filename}", file.content_type)

    if not upload_info:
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

    try:
        db.add(db_file)
        db.commit()
        db.refresh(db_file)
        return upload_info  # Return upload info with performance metrics
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to save file metadata: {str(e)}")

@router.get("/{capture_id}/files", response_model=List[FileResponse])
def get_capture_files(
    capture_id: int,
    current_user: dict = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """Get all files for a specific capture."""
    capture = db.query(Capture).filter(Capture.id == capture_id).first()
    if not capture:
        raise HTTPException(status_code=404, detail="Capture not found")
    
    files = db.query(ProjectFile).filter(ProjectFile.capture_id == capture_id).all()
    return files
# Add this to your captures.py to improve file type detection

@router.get("/{capture_id}/files/images", response_model=List[FileResponse])
def get_capture_images(
    capture_id: int,
    current_user: dict = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """Get all Insta360 photo files (.insp) for a specific capture."""
    capture = db.query(Capture).filter(Capture.id == capture_id).first()
    if not capture:
        raise HTTPException(status_code=404, detail="Capture not found")
    
    # Only Insta360 photo files (.insp)
    files = db.query(ProjectFile).filter(
        ProjectFile.capture_id == capture_id
    ).all()
    
    # Filter to include only .insp files
    image_files = [f for f in files if f.file_name.lower().endswith('.insp')]
    
    return image_files

@router.get("/{capture_id}/files/videos", response_model=List[FileResponse])
def get_capture_videos(
    capture_id: int,
    current_user: dict = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """Get all Insta360 video files (.insv) for a specific capture."""
    capture = db.query(Capture).filter(Capture.id == capture_id).first()
    if not capture:
        raise HTTPException(status_code=404, detail="Capture not found")
    
    # Only Insta360 video files (.insv)
    files = db.query(ProjectFile).filter(
        ProjectFile.capture_id == capture_id
    ).all()
    
    # Filter to include only .insv files
    video_files = [f for f in files if f.file_name.lower().endswith('.insv')]
    
    return video_files

@router.delete("/{capture_id}/files/{file_id}")
def delete_capture_file(
    capture_id: int,
    file_id: int,
    current_user: dict = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """Delete a specific file from a capture."""
    file_record = db.query(ProjectFile).filter(
        ProjectFile.id == file_id,
        ProjectFile.capture_id == capture_id
    ).first()
    
    if not file_record:
        raise HTTPException(status_code=404, detail="File not found")
    
    db.delete(file_record)
    db.commit()
    return {"message": "File deleted successfully"}

# ============ CAPTURE STATISTICS ============
# Update your capture stats logic to handle Insta360 files

@router.get("/{capture_id}/stats")
def get_capture_stats(
    capture_id: int,
    current_user: dict = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """Get statistics for a capture (file counts, total size, etc.)."""
    capture = db.query(Capture).filter(Capture.id == capture_id).first()
    if not capture:
        raise HTTPException(status_code=404, detail="Capture not found")
    
    # Get file statistics
    files = db.query(ProjectFile).filter(ProjectFile.capture_id == capture_id).all()
    
    total_files = len(files)
    total_size = sum(file.file_size for file in files)
    
    # Count only Insta360 files
    image_files = [f for f in files if f.file_name.lower().endswith('.insp')]
    video_files = [f for f in files if f.file_name.lower().endswith('.insv')]
    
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