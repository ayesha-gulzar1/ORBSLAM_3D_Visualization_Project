from fastapi import APIRouter, Depends, HTTPException, UploadFile, File, Form, Request
from sqlalchemy.orm import Session
from typing import List, Optional,Dict,Any
from database import get_db
from tables import Project, FloorPlan, ProjectFile
from utils.s3_helpers import enhanced_s3_manager as s3_manager  # 🚀 Use enhanced manager
from utils.auth_helpers import get_current_user
from utils.logger import logger
import time
from PIL import Image
import math  # Add this import for the math.sqrt function used in validation
from models.floorplans import FloorPlanResponse, FloorPlanUpdate,ValidationRequest
import io
import os
import fitz  

router = APIRouter(prefix="/floor-plans", tags=["floor-plans"])

ALLOWED_EXTENSIONS = {'pdf', 'jpeg', 'png', 'jpg'}

# Endpoint to get all floor plans for a project
@router.get("/projects/{project_id}/floor-plans", response_model=List[FloorPlanResponse])
def get_project_floor_plans(
    project_id: int,
    current_user: dict = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """Get all floor plans for a project."""
    user_id = current_user.get('user_id')
    logger.info(f"User {user_id} requesting floor plans for project {project_id}")
    
    try:
        project = db.query(Project).filter(Project.id == project_id).first()
        if not project:
            logger.warning(f"Project {project_id} not found for floor plans request")
            raise HTTPException(status_code=404, detail="Project not found")

        floor_plans = db.query(FloorPlan).filter(FloorPlan.project_id == project_id).all()
        logger.info(f"Retrieved {len(floor_plans)} floor plans for project {project_id}")
        return floor_plans

    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error retrieving floor plans for project {project_id}: {str(e)}")
        raise HTTPException(status_code=500, detail=f"Failed to retrieve floor plans: {str(e)}")


# Endpoint to get a specific floor plan by ID
@router.get("/floor-plans/{floor_plan_id}", response_model=FloorPlanResponse)
def get_floor_plan(
    floor_plan_id: int,
    current_user: dict = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """Get a specific floor plan by ID."""
    user_id = current_user.get('user_id')
    logger.info(f"User {user_id} requesting floor plan {floor_plan_id}")
    
    try:
        floor_plan = db.query(FloorPlan).filter(FloorPlan.id == floor_plan_id).first()
        if not floor_plan:
            logger.warning(f"Floor plan {floor_plan_id} not found")
            raise HTTPException(status_code=404, detail="Floor plan not found")

        logger.info(f"Retrieved floor plan {floor_plan_id}")
        return floor_plan

    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error retrieving floor plan {floor_plan_id}: {str(e)}")
        raise HTTPException(status_code=500, detail=f"Failed to retrieve floor plan: {str(e)}")


# Endpoint to create a new floor plan for a project
@router.post("/projects/{project_id}/floor-plans", response_model=FloorPlanResponse)
async def create_floor_plan(
    project_id: int,
    file: UploadFile = File(...),
    name: str = Form(...),
    description: str = Form(""),
    current_user: dict = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """Upload and create a new floor plan for a project."""
    start_time = time.time()
    user_id = current_user.get('user_id')
    logger.info(f"User {user_id} creating floor plan '{name}' for project {project_id}")

    try:
        # Verify project exists
        project = db.query(Project).filter(Project.id == project_id).first()
        if not project:
            logger.warning(f"Project {project_id} not found for floor plan creation")
            raise HTTPException(status_code=404, detail="Project not found")

        # Validate file extension
        if not file.filename:
            raise HTTPException(status_code=400, detail="No filename provided")
            
        file_extension = file.filename.split('.')[-1].lower()
        if file_extension not in ALLOWED_EXTENSIONS:
            raise HTTPException(status_code=400, detail=f"File type {file_extension} not allowed. Allowed types: {', '.join(ALLOWED_EXTENSIONS)}")

        # Initialize dimensions
        width_pixels = None
        height_pixels = None

        # If image file (jpg, jpeg, png), get image dimensions
        if file_extension in {'jpg', 'jpeg', 'png'}:
            file_data = await file.read()
            try:
                image = Image.open(io.BytesIO(file_data))
                width_pixels, height_pixels = image.size
                logger.info(f"Floor plan image dimensions: {width_pixels}x{height_pixels} pixels")
            except Exception as e:
                logger.error(f"Failed to read image dimensions: {str(e)}")
                raise HTTPException(status_code=400, detail="Invalid image file")
            await file.seek(0)

        # If PDF file, get dimensions of the first page
        elif file_extension == 'pdf':
            file_data = await file.read()
            try:
                pdf_document = fitz.open(io.BytesIO(file_data))
                # Get the dimensions of the first page
                page = pdf_document[0]
                # Convert PDF points to pixels (assuming 72 DPI)
                width_pixels = int(page.rect.width)
                height_pixels = int(page.rect.height)
                logger.info(f"Floor plan PDF page dimensions: {width_pixels}x{height_pixels} points")
                pdf_document.close()
            except Exception as e:
                logger.error(f"Failed to read PDF dimensions: {str(e)}")
                raise HTTPException(status_code=400, detail="Invalid PDF file")
            await file.seek(0)

        # Generate S3 key for floor plan
        timestamp = int(time.time())
        safe_name = name.replace(' ', '_').replace('/', '_')
        s3_key = f"{project.s3_base_path}/floor-plans/{safe_name}_{timestamp}.{file_extension}"

        # Upload to S3 using the enhanced method
        logger.info(f"Uploading floor plan to S3: {s3_key}")
        upload_result = await s3_manager.upload_file_streaming_smart_enhanced(file, s3_key, file.content_type)

        if not upload_result:
            raise HTTPException(status_code=500, detail="Failed to upload floor plan")

        # Process optional description
        processed_description = description if description.strip() else None

        db_floor_plan = FloorPlan(
            project_id=project_id,
            name=name,
            description=processed_description,
            s3_key=upload_result["s3_key"],
            s3_url=upload_result["s3_url"],
            width_pixels=width_pixels,
            height_pixels=height_pixels,
        )

        db.add(db_floor_plan)
        db.commit()
        db.refresh(db_floor_plan)

        # Create file record for tracking
        db_file = ProjectFile(
            project_id=project_id,
            floor_plan_id=db_floor_plan.id,
            file_name=file.filename,
            file_type=file.content_type or f"image/{file_extension}",
            file_size=upload_result["size"],
            s3_key=upload_result["s3_key"],
            s3_url=upload_result["s3_url"]
        )
        db.add(db_file)
        db.commit()

        total_elapsed = time.time() - start_time
        logger.info(f"Successfully created floor plan '{name}' for project {project_id} in {total_elapsed:.2f}s (dimensions: {width_pixels}x{height_pixels})")
        return db_floor_plan

    except HTTPException:
        raise
    except Exception as e:
        total_elapsed = time.time() - start_time
        logger.error(f"Error creating floor plan for project {project_id} after {total_elapsed:.2f}s: {str(e)}")
        db.rollback()
        raise HTTPException(status_code=500, detail=f"Failed to create floor plan: {str(e)}")


# Endpoint to update an existing floor plan
@router.put("/floor-plans/{floor_plan_id}", response_model=FloorPlanResponse)
async def update_floor_plan(
    floor_plan_id: int,
    name: Optional[str] = Form(None),          
    description: Optional[str] = Form(None),    
    new_file: Optional[UploadFile] = File(None), 
    current_user: dict = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """Update a floor plan and optionally replace its file."""
    user_id = current_user.get('user_id')
    
    # Build update data from form fields
    update_data = {}
    if name is not None:
        update_data['name'] = name
    if description is not None:
        update_data['description'] = description
        
    logger.info(f"User {user_id} updating floor plan {floor_plan_id} with data: {update_data}")

    try:
        floor_plan = db.query(FloorPlan).filter(FloorPlan.id == floor_plan_id).first()
        if not floor_plan:
            logger.warning(f"Floor plan {floor_plan_id} not found for update")
            raise HTTPException(status_code=404, detail="Floor plan not found")

        # If a new file is uploaded, process it
        if new_file and new_file.filename:  # ✅ Check both conditions
            file_extension = new_file.filename.split('.')[-1].lower()
            if file_extension not in ALLOWED_EXTENSIONS:
                raise HTTPException(status_code=400, detail=f"File type {file_extension} not allowed. Allowed types: {', '.join(ALLOWED_EXTENSIONS)}")

            # ✅ FIXED: Use existing name or provided name for S3 key
            file_name_for_s3 = name if name else floor_plan.name
            timestamp = int(time.time())
            safe_name = file_name_for_s3.replace(' ', '_').replace('/', '_')
            
            # ✅ FIXED: Get project relationship properly
            project = db.query(Project).filter(Project.id == floor_plan.project_id).first()
            if not project:
                raise HTTPException(status_code=404, detail="Associated project not found")
                
            s3_key = f"{project.s3_base_path}/floor-plans/{safe_name}_{timestamp}.{file_extension}"

            logger.info(f"Uploading new floor plan to S3: {s3_key}")
            upload_result = await s3_manager.upload_file_streaming_smart_enhanced(new_file, s3_key, new_file.content_type)

            if not upload_result:
                raise HTTPException(status_code=500, detail="Failed to upload new floor plan")

            # ✅ FIXED: Update dimensions based on file type
            width_pixels = None
            height_pixels = None
            
            # Get image dimensions
            if file_extension in {'jpg', 'jpeg', 'png'}:
                file_data = await new_file.read()
                try:
                    image = Image.open(io.BytesIO(file_data))
                    width_pixels, height_pixels = image.size
                    logger.info(f"New floor plan image dimensions: {width_pixels}x{height_pixels} pixels")
                except Exception as e:
                    logger.error(f"Failed to read image dimensions: {str(e)}")
                await new_file.seek(0)
            elif file_extension == 'pdf':
                file_data = await new_file.read()
                try:
                    import fitz  # PyMuPDF
                    pdf_document = fitz.open(io.BytesIO(file_data))
                    page = pdf_document[0]
                    width_pixels = int(page.rect.width)
                    height_pixels = int(page.rect.height)
                    logger.info(f"New floor plan PDF dimensions: {width_pixels}x{height_pixels} points")
                    pdf_document.close()
                except Exception as e:
                    logger.error(f"Failed to read PDF dimensions: {str(e)}")

            # Update floor plan file details
            floor_plan.s3_key = upload_result["s3_key"]
            floor_plan.s3_url = upload_result["s3_url"]
            if width_pixels and height_pixels:
                floor_plan.width_pixels = width_pixels
                floor_plan.height_pixels = height_pixels

        # Update other provided fields
        for field, value in update_data.items():
            setattr(floor_plan, field, value)

        db.commit()
        db.refresh(floor_plan)

        logger.info(f"Successfully updated floor plan {floor_plan_id}")
        return floor_plan

    except HTTPException:
        raise
    except Exception as e:
        db.rollback()
        logger.error(f"Error updating floor plan {floor_plan_id}: {str(e)}")
        raise HTTPException(status_code=500, detail=f"Failed to update floor plan: {str(e)}")


# Endpoint to delete a floor plan
@router.delete("/floor-plans/{floor_plan_id}", status_code=204)
async def delete_floor_plan(
    floor_plan_id: int,
    current_user: dict = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """Delete a floor plan and its associated files from S3."""
    user_id = current_user.get('user_id')
    logger.info(f"User {user_id} deleting floor plan {floor_plan_id}")

    try:
        floor_plan = db.query(FloorPlan).filter(FloorPlan.id == floor_plan_id).first()
        if not floor_plan:
            logger.warning(f"Floor plan {floor_plan_id} not found for deletion")
            raise HTTPException(status_code=404, detail="Floor plan not found")

        # Get associated files for S3 cleanup
        files = db.query(ProjectFile).filter(ProjectFile.floor_plan_id == floor_plan_id).all()
        s3_keys = [f.s3_key for f in files if f.s3_key]

        # Delete from database
        db.query(ProjectFile).filter(ProjectFile.floor_plan_id == floor_plan_id).delete()
        db.delete(floor_plan)
        db.flush()

        # Clean up S3 objects
        if s3_keys:
            try:
                await s3_manager.delete_multiple_objects(s3_keys)
                logger.info(f"Deleted {len(s3_keys)} S3 objects for floor plan {floor_plan_id}")
            except Exception as s3_error:
                logger.error(f"S3 cleanup failed for floor plan {floor_plan_id}: {str(s3_error)}")
                db.rollback()
                raise HTTPException(status_code=500, detail=f"Failed to delete S3 objects: {str(s3_error)}")

        # Delete main floor plan file from S3
        if floor_plan.s3_key:
            try:
                await s3_manager.delete_single_object(floor_plan.s3_key)
                logger.info(f"Deleted floor plan file from S3: {floor_plan.s3_key}")
            except Exception as s3_error:
                logger.warning(f"Failed to delete floor plan file from S3: {str(s3_error)}")

        db.commit()
        logger.info(f"Successfully deleted floor plan {floor_plan_id}")
        return None

    except HTTPException:
        raise
    except Exception as e:
        db.rollback()
        logger.error(f"Error deleting floor plan {floor_plan_id}: {str(e)}")
        raise HTTPException(status_code=500, detail=f"Failed to delete floor plan: {str(e)}")