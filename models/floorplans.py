from datetime import datetime
from pydantic import BaseModel, Field
from typing import Optional,Dict,Any

# FloorPlan Models
class FloorPlanBase(BaseModel):
    name: str = Field(..., description="Name of the floor plan")
    description: Optional[str] = Field(None, description="Description of the floor plan")

class FloorPlanCreate(FloorPlanBase):
    pass

class FloorPlanUpdate(BaseModel):
    name: Optional[str] = None
    description: Optional[str] = None

class FloorPlanResponse(BaseModel):
    id: int
    project_id: int
    name: str
    description: Optional[str]
    s3_key: str
    s3_url: str
    width_pixels: Optional[int]
    height_pixels: Optional[int]
    scale_reference: Optional[float] = None  # ✅ FIXED: Added default None
    created_at: datetime
    updated_at: datetime

    class Config:
        from_attributes = True

# Calibration Models
class StartPointRequest(BaseModel):
    floor_plan_id: int = Field(..., description="ID of the selected floor plan")
    start_point_x: float = Field(..., description="X coordinate of start point on floor plan")
    start_point_y: float = Field(..., description="Y coordinate of start point on floor plan")

class CalibrationRequest(BaseModel):
    grid_point_1_x: float = Field(..., description="First grid point X coordinate")
    grid_point_1_y: float = Field(..., description="First grid point Y coordinate")
    grid_point_2_x: float = Field(..., description="Second grid point X coordinate")
    grid_point_2_y: float = Field(..., description="Second grid point Y coordinate")
    real_world_distance: float = Field(..., description="Real world distance between grid points in meters")

class CalibrationResponse(BaseModel):
    scale_pixels_per_meter: float = Field(..., description="Calculated scale in pixels per meter")
    rotation_degrees_offset: float = Field(..., description="Calculated rotation offset in degrees")
    grid_line_length_pixels: float = Field(..., description="Length of grid line in pixels")

# Updated Capture Models with calibration
class CaptureInitializeResponse(BaseModel):
    id: int
    project_id: int
    name: str
    status: str
    created_at: datetime

class CaptureStatusResponse(BaseModel):
    id: int
    project_id: int
    name: str
    status: str
    floor_plan_id: Optional[int]
    start_point_x: Optional[float]
    start_point_y: Optional[float]
    scale_pixels_per_meter: Optional[float]
    rotation_degrees_offset: Optional[float]

    # Trajectory Data Fields
    trajectory_s3_urls: Optional[Dict[str, Any]] = None
    trajectory_files_uploaded_at: Optional[datetime] = None
    trajectory_keyframe_s3_url: Optional[str] = None
    trajectory_camera_s3_url: Optional[str] = None
    trajectory_json_s3_url: Optional[str] = None
    
    # 🔧 NEW: Frame Extraction Status Fields
    # These fields correspond to the new columns in the 'captures' table.
    frame_extraction_status: Optional[str] = Field(None, description="Status of the 360 frame extraction process (e.g., pending, processing, complete, failed)")
    frames_s3_prefix: Optional[str] = Field(None, description="S3 prefix (folder) where extracted frames are stored")
    frame_count: int = Field(0, description="The total number of extracted 360 frames")
    frame_extraction_error: Optional[str] = Field(None, description="Any error message from the frame extraction process")

    created_at: datetime

    class Config:
        from_attributes = True