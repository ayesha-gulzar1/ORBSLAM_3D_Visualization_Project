from fastapi import APIRouter, Depends, HTTPException, UploadFile, File
from sqlalchemy.orm import Session
from typing import List, Optional
from database import get_db
from tables import Project, ProjectFile, Capture
from utils.s3_helpers import s3_manager
from utils.auth_helpers import get_current_user
from utils.logger import logger
from pydantic import BaseModel
from datetime import datetime
import time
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
    start_time = time.time()
    user_id = current_user.get('user_id', 'unknown')
    logger.info(f"User {user_id} creating new project: '{project.name}' at location: '{project.location}'")
    
    try:
        # Create project in database
        db_project = Project(
            name=project.name,
            description=project.description,
            location=project.location
        )
        db.add(db_project)
        db.flush()  # Get the project ID without committing
        
        logger.info(f"Created project in database with ID: {db_project.id}")

        try:
            # Create S3 directory structure
            logger.info(f"Creating S3 directory structure for project {db_project.id}")
            s3_start_time = time.time()
            s3_base_path = await s3_manager.create_project_structure(db_project.id)
            s3_elapsed = time.time() - s3_start_time
            
            db_project.s3_base_path = s3_base_path
            db.commit()
            db.refresh(db_project)
            
            total_elapsed = time.time() - start_time
            logger.info(f"Successfully created project '{project.name}' (ID: {db_project.id}) in {total_elapsed:.2f}s (S3: {s3_elapsed:.2f}s)")
            return db_project
            
        except Exception as e:
            logger.error(f"S3 setup failed for project {db_project.id}: {str(e)}")
            db.rollback()
            raise HTTPException(status_code=500, detail=f"Failed to create project structure: {str(e)}")
            
    except HTTPException:
        raise
    except Exception as e:
        total_elapsed = time.time() - start_time
        logger.error(f"Error creating project '{project.name}' after {total_elapsed:.2f}s: {str(e)}")
        db.rollback()
        raise HTTPException(status_code=500, detail=f"Failed to create project: {str(e)}")

@router.get("/", response_model=List[ProjectResponse])
def get_all_projects(
    current_user: dict = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """Get all projects."""
    start_time = time.time()
    user_id = current_user.get('user_id', 'unknown')
    logger.info(f"User {user_id} requesting all projects")
    
    try:
        projects = db.query(Project).all()
        elapsed_time = time.time() - start_time
        logger.info(f"Retrieved {len(projects)} projects for user {user_id} in {elapsed_time:.2f}s")
        return projects
        
    except Exception as e:
        elapsed_time = time.time() - start_time
        logger.error(f"Error retrieving projects for user {user_id} after {elapsed_time:.2f}s: {str(e)}")
        raise HTTPException(status_code=500, detail=f"Failed to retrieve projects: {str(e)}")


@router.get("/{project_id}", response_model=ProjectResponse)
async def get_project(
    project_id: int,
    current_user: dict = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """Get a project by its ID."""
    user_id = current_user.get('user_id', 'unknown')
    logger.info(f"User {user_id} requesting project {project_id}")
    
    try:
        project = db.query(Project).filter(Project.id == project_id).first()
        if not project:
            logger.warning(f"Project {project_id} not found for user {user_id}")
            raise HTTPException(status_code=404, detail="Project not found")
        
        logger.info(f"Successfully retrieved project {project_id} ('{project.name}') for user {user_id}")
        return project
        
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error retrieving project {project_id} for user {user_id}: {str(e)}")
        raise HTTPException(status_code=500, detail=f"Failed to retrieve project: {str(e)}")

@router.get("/{project_id}/summary")
def get_project_summary(
    project_id: int,
    current_user: dict = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """Get project summary with capture and file counts."""
    start_time = time.time()
    user_id = current_user.get('user_id', 'unknown')
    logger.info(f"User {user_id} requesting summary for project {project_id}")
    
    try:
        project = db.query(Project).filter(Project.id == project_id).first()
        if not project:
            logger.warning(f"Project {project_id} not found for summary request by user {user_id}")
            raise HTTPException(status_code=404, detail="Project not found")
        
        # Get capture count
        capture_count = db.query(Capture).filter(Capture.project_id == project_id).count()
        
        # Get file counts
        total_files = db.query(ProjectFile).filter(ProjectFile.project_id == project_id).count()
        
        elapsed_time = time.time() - start_time
        status = "Active" if capture_count > 0 else "Inactive"
        logger.info(f"Generated summary for project {project_id} ('{project.name}'): {capture_count} captures, {total_files} files, status: {status} - in {elapsed_time:.2f}s")
        
        return {
            "project": project,
            "capture_count": capture_count,
            "total_files": total_files,
            "status": status
        }
        
    except HTTPException:
        raise
    except Exception as e:
        elapsed_time = time.time() - start_time
        logger.error(f"Error generating summary for project {project_id} after {elapsed_time:.2f}s: {str(e)}")
        raise HTTPException(status_code=500, detail=f"Failed to generate project summary: {str(e)}")

@router.put("/{project_id}", response_model=ProjectResponse)
def update_project(
    project_id: int,
    project_update: ProjectUpdate,
    current_user: dict = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """Update a project."""
    user_id = current_user.get('user_id', 'unknown')
    update_data = project_update.dict(exclude_unset=True)
    logger.info(f"User {user_id} updating project {project_id} with data: {update_data}")
    
    try:
        project = db.query(Project).filter(Project.id == project_id).first()
        if not project:
            logger.warning(f"Project {project_id} not found for update by user {user_id}")
            raise HTTPException(status_code=404, detail="Project not found")
        
        # Log the original values for audit trail
        original_data = {field: getattr(project, field) for field in update_data.keys()}
        logger.info(f"Original project {project_id} data: {original_data}")
        
        # Update only provided fields
        for field, value in update_data.items():
            setattr(project, field, value)
        
        db.commit()
        db.refresh(project)
        
        logger.info(f"Successfully updated project {project_id} ('{project.name}') by user {user_id}")
        return project
        
    except HTTPException:
        raise
    except Exception as e:
        db.rollback()
        logger.error(f"Error updating project {project_id} by user {user_id}: {str(e)}")
        raise HTTPException(status_code=500, detail=f"Failed to update project: {str(e)}")


# FOR projects.py - CORRECTED project delete endpoint  
@router.delete("/{project_id}", status_code=204)
async def delete_project(
    project_id: int,
    current_user: dict = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """
    Delete a project and cascade delete all related data:
    - All captures and their files
    - All S3 objects under projects/{project_id}/
    - All database records (files, captures, project)
    
    This operation is transactional and will rollback on any failure.
    """
    # Verify project exists first
    project = db.query(Project).filter(Project.id == project_id).first()
    if not project:
        raise HTTPException(status_code=404, detail="Project not found")
    
    logger.info(f"Starting cascade delete for project {project_id} ({project.name}) by user {current_user.get('user_id', 'unknown')}")
    
    try:
        # Step 1: Get statistics for logging
        captures = db.query(Capture).filter(Capture.project_id == project_id).all()
        capture_count = len(captures)
        capture_ids = [c.id for c in captures]
        
        # Step 2: Get all files for S3 cleanup before DB deletion
        files_to_delete = db.query(ProjectFile).filter(ProjectFile.project_id == project_id).all()
        s3_keys_to_delete = [f.s3_key for f in files_to_delete if f.s3_key]
        
        logger.info(f"Project {project_id}: Found {capture_count} captures, {len(files_to_delete)} files to delete")
        
        # Step 3: Delete from database (CASCADE will handle related records)
        # Delete files first (they reference captures)
        deleted_files = db.query(ProjectFile).filter(ProjectFile.project_id == project_id).delete()
        
        # Delete captures
        deleted_captures = db.query(Capture).filter(Capture.project_id == project_id).delete()
        
        # Delete project
        project_name = project.name  # Store name for logging
        db.delete(project)
        
        # Flush changes but don't commit yet
        db.flush()
        logger.info(f"Deleted {deleted_files} files, {deleted_captures} captures, and project from database")
        
        # Step 4: Clean up S3 objects
        try:
            # Delete individual files first (check existence)
            if s3_keys_to_delete:
                existing_keys = []
                for s3_key in s3_keys_to_delete:
                    if await s3_manager.object_exists(s3_key):
                        existing_keys.append(s3_key)
                
                if existing_keys:
                    await s3_manager.delete_multiple_objects(existing_keys)
                    logger.info(f"Deleted {len(existing_keys)} existing individual S3 objects")
                else:
                    logger.info("No existing individual S3 objects found")
            
            # Delete entire project directory structure
            await s3_manager.delete_project_directory(project_id)
            logger.info(f"Deleted S3 directory structure for project {project_id}")
            
        except Exception as s3_error:
            logger.error(f"S3 cleanup failed for project {project_id}: {str(s3_error)}")
            # Rollback database changes
            db.rollback()
            raise HTTPException(
                status_code=500, 
                detail=f"Failed to delete S3 objects: {str(s3_error)}"
            )
        
        # Step 5: Commit database transaction
        db.commit()
        logger.info(f"Successfully deleted project '{project_name}' (ID: {project_id}) and all related data")
        
        # Return 204 No Content (no response body)
        return None
        
    except HTTPException:
        # Re-raise HTTP exceptions as-is
        raise
    except Exception as e:
        logger.error(f"Unexpected error deleting project {project_id}: {str(e)}")
        db.rollback()
        raise HTTPException(
            status_code=500, 
            detail=f"Failed to delete project: {str(e)}"
        )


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
    user_id = current_user.get('user_id', 'unknown')
    logger.info(f"User {user_id} creating capture '{capture.name}' in project {project_id}")
    
    try:
        # Verify project exists
        project = db.query(Project).filter(Project.id == project_id).first()
        if not project:
            logger.warning(f"Project {project_id} not found for capture creation by user {user_id}")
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
            
            logger.info(f"Successfully created capture '{capture.name}' (ID: {db_capture.id}) in project {project_id} by user {user_id}")
            return db_capture
            
        except Exception as e:
            logger.error(f"Database error creating capture '{capture.name}' in project {project_id}: {str(e)}")
            db.rollback()
            raise HTTPException(status_code=500, detail=f"Failed to create capture: {str(e)}")
            
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error creating capture '{capture.name}' in project {project_id} by user {user_id}: {str(e)}")
        raise HTTPException(status_code=500, detail=f"Failed to create capture: {str(e)}")

@router.get("/{project_id}/captures", response_model=List[CaptureResponse])
def get_project_captures(
    project_id: int,
    current_user: dict = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """Get all captures for a project."""
    user_id = current_user.get('user_id', 'unknown')
    logger.info(f"User {user_id} requesting captures for project {project_id}")
    
    try:
        project = db.query(Project).filter(Project.id == project_id).first()
        if not project:
            logger.warning(f"Project {project_id} not found for captures request by user {user_id}")
            raise HTTPException(status_code=404, detail="Project not found")
        
        captures = db.query(Capture).filter(Capture.project_id == project_id).all()
        logger.info(f"Retrieved {len(captures)} captures for project {project_id} ('{project.name}')")
        return captures
        
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error retrieving captures for project {project_id}: {str(e)}")
        raise HTTPException(status_code=500, detail=f"Failed to retrieve captures: {str(e)}")

# ============ PROJECT-RELATED FILE ENDPOINTS ============
# Keep only project-scoped file endpoints here

@router.get("/{project_id}/files", response_model=List[FileResponse])
def get_project_files(
    project_id: int,
    current_user: dict = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """Get all files associated with a project."""
    user_id = current_user.get('user_id', 'unknown')
    logger.info(f"User {user_id} requesting files for project {project_id}")
    
    try:
        project = db.query(Project).filter(Project.id == project_id).first()
        if not project:
            logger.warning(f"Project {project_id} not found for files request by user {user_id}")
            raise HTTPException(status_code=404, detail="Project not found")

        files = db.query(ProjectFile).filter(ProjectFile.project_id == project_id).all()
        logger.info(f"Retrieved {len(files)} files for project {project_id} ('{project.name}')")
        return files
        
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error retrieving files for project {project_id}: {str(e)}")
        raise HTTPException(status_code=500, detail=f"Failed to retrieve files: {str(e)}")

# ============ DIRECTORY ENDPOINTS (for S3 structure) ============

@router.get("/{project_id}/directories", response_model=List[DirectoryResponse])
async def get_project_directories(
    project_id: int,
    current_user: dict = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """Get all directories associated with a project."""
    start_time = time.time()
    user_id = current_user.get('user_id', 'unknown')
    logger.info(f"User {user_id} requesting directories for project {project_id}")
    
    try:
        # Verify project exists
        project = db.query(Project).filter(Project.id == project_id).first()
        if not project:
            logger.warning(f"Project {project_id} not found for directories request by user {user_id}")
            raise HTTPException(status_code=404, detail="Project not found")
        
        # Get directory structure from S3
        try:
            logger.info(f"Fetching S3 directory structure for project {project_id}")
            s3_start_time = time.time()
            directories = await s3_manager.list_project_directories(project_id)
            s3_elapsed = time.time() - s3_start_time
            
            total_elapsed = time.time() - start_time
            logger.info(f"Retrieved {len(directories)} directories for project {project_id} in {total_elapsed:.2f}s (S3: {s3_elapsed:.2f}s)")
            return directories
            
        except Exception as e:
            logger.error(f"S3 error listing directories for project {project_id}: {str(e)}")
            raise HTTPException(status_code=500, detail=f"Failed to list directories: {str(e)}")
            
    except HTTPException:
        raise
    except Exception as e:
        total_elapsed = time.time() - start_time
        logger.error(f"Error listing directories for project {project_id} after {total_elapsed:.2f}s: {str(e)}")
        raise HTTPException(status_code=500, detail=f"Failed to list directories: {str(e)}")