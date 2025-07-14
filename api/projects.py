from fastapi import APIRouter, Depends, HTTPException, UploadFile, File
from sqlalchemy.orm import Session
from typing import List, Optional
from database import get_db
from tables import Project, ProjectFile, Capture
from utils.s3_helpers import s3_manager
from utils.auth_helpers import get_current_user
from pydantic import BaseModel
from datetime import datetime
from models.projects import (
    ProjectBase, ProjectCreate, ProjectResponse, ProjectUpdate, 
    CaptureCreate, CaptureResponse, CaptureUpdate,
    FileResponse, DirectoryResponse
)

router = APIRouter(prefix="/projects", tags=["projects"])

# ============ PROJECT ENDPOINTS ONLY ============

@router.post("/", response_model=ProjectResponse)
async def create_project(
    project: ProjectCreate,
    current_user: dict = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """Create a new project with S3 directory structure."""
    # Create project in database
    db_project = Project(
        name=project.name,
        description=project.description,
        location=project.location
    )
    db.add(db_project)
    db.flush()  # Get the project ID without committing

    try:
        # Create S3 directory structure
        s3_base_path = await s3_manager.create_project_structure(db_project.id)
        db_project.s3_base_path = s3_base_path
        db.commit()
        db.refresh(db_project)
        return db_project
    except Exception as e:
        db.rollback()
        raise HTTPException(status_code=500, detail=f"Failed to create project: {str(e)}")

@router.get("/", response_model=List[ProjectResponse])
def get_all_projects(
    current_user: dict = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """Get all projects."""
    projects = db.query(Project).all()
    return projects


@router.get("/{project_id}", response_model=ProjectResponse)
async def get_project(
    project_id: int,
    current_user: dict = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """Get a project by its ID."""
    project = db.query(Project).filter(Project.id == project_id).first()
    if not project:
        raise HTTPException(status_code=404, detail="Project not found")
    return project

@router.get("/{project_id}/summary")
def get_project_summary(
    project_id: int,
    current_user: dict = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """Get project summary with capture and file counts."""
    project = db.query(Project).filter(Project.id == project_id).first()
    if not project:
        raise HTTPException(status_code=404, detail="Project not found")
    
    # Get capture count
    capture_count = db.query(Capture).filter(Capture.project_id == project_id).count()
    
    # Get file counts
    total_files = db.query(ProjectFile).filter(ProjectFile.project_id == project_id).count()
    
    return {
        "project": project,
        "capture_count": capture_count,
        "total_files": total_files,
        "status": "Active" if capture_count > 0 else "Inactive"
    }

@router.put("/{project_id}", response_model=ProjectResponse)
def update_project(
    project_id: int,
    project_update: ProjectUpdate,
    current_user: dict = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """Update a project."""
    project = db.query(Project).filter(Project.id == project_id).first()
    if not project:
        raise HTTPException(status_code=404, detail="Project not found")
    
    # Update only provided fields
    update_data = project_update.dict(exclude_unset=True)
    for field, value in update_data.items():
        setattr(project, field, value)
    
    db.commit()
    db.refresh(project)
    return project

@router.delete("/{project_id}")
def delete_project(
    project_id: int,
    current_user: dict = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """Delete a project and all its captures and files."""
    project = db.query(Project).filter(Project.id == project_id).first()
    if not project:
        raise HTTPException(status_code=404, detail="Project not found")
    
    db.delete(project)
    db.commit()
    return {"message": "Project deleted successfully"}

# ============ PROJECT-RELATED CAPTURE ENDPOINTS ============
# Keep only the project-scoped capture endpoints here

@router.post("/{project_id}/captures", response_model=CaptureResponse)
def create_capture(
    project_id: int,
    capture: CaptureCreate,
    current_user: dict = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """Create a new capture within a project."""
    # Verify project exists
    project = db.query(Project).filter(Project.id == project_id).first()
    if not project:
        raise HTTPException(status_code=404, detail="Project not found")
    
    # Create capture
    db_capture = Capture(
        project_id=project_id,
        name=capture.name,
        description=capture.description,
        capture_date=capture.capture_date
    )
    
    try:
        db.add(db_capture)
        db.commit()
        db.refresh(db_capture)
        return db_capture
    except Exception as e:
        db.rollback()
        raise HTTPException(status_code=500, detail=f"Failed to create capture: {str(e)}")

@router.get("/{project_id}/captures", response_model=List[CaptureResponse])
def get_project_captures(
    project_id: int,
    current_user: dict = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """Get all captures for a project."""
    project = db.query(Project).filter(Project.id == project_id).first()
    if not project:
        raise HTTPException(status_code=404, detail="Project not found")
    
    captures = db.query(Capture).filter(Capture.project_id == project_id).all()
    return captures

# ============ PROJECT-RELATED FILE ENDPOINTS ============
# Keep only project-scoped file endpoints here

@router.get("/{project_id}/files", response_model=List[FileResponse])
def get_project_files(
    project_id: int,
    current_user: dict = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """Get all files associated with a project."""
    project = db.query(Project).filter(Project.id == project_id).first()
    if not project:
        raise HTTPException(status_code=404, detail="Project not found")

    files = db.query(ProjectFile).filter(ProjectFile.project_id == project_id).all()
    return files

# ============ DIRECTORY ENDPOINTS (for S3 structure) ============

@router.get("/{project_id}/directories", response_model=List[DirectoryResponse])
async def get_project_directories(
    project_id: int,
    current_user: dict = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """Get all directories associated with a project."""
    # Verify project exists
    project = db.query(Project).filter(Project.id == project_id).first()
    if not project:
        raise HTTPException(status_code=404, detail="Project not found")
    
    # Get directory structure from S3
    try:
        directories = await s3_manager.list_project_directories(project_id)
        return directories
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to list directories: {str(e)}")