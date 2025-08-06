from datetime import datetime
from pydantic import BaseModel, Field
from typing import List, Optional

# Project Models
class ProjectBase(BaseModel):
    name: str = Field(..., description="Name of the project")
    description: Optional[str] = Field(None, description="Description of the project")
    location: str = Field(..., description="Location of the project")

class ProjectCreate(ProjectBase):
    pass

class ProjectUpdate(BaseModel):
    name: Optional[str] = None
    description: Optional[str] = None
    location: Optional[str] = None

class ProjectResponse(BaseModel):
    id: int
    name: str
    description: Optional[str]
    location: str
    s3_base_path: str
    created_at: datetime
    updated_at: datetime

    class Config:
        from_attributes = True

# Capture Models
class CaptureBase(BaseModel):
    name: str = Field(..., description="Name of the capture")
    description: Optional[str] = Field(None, description="Description of the capture")
    capture_date: datetime = Field(..., description="Date and time of the capture")

class CaptureCreate(CaptureBase):
    pass

class CaptureResponse(BaseModel):
    id: int
    project_id: int
    name: str
    description: Optional[str]
    capture_date: datetime
    created_at: datetime

    class Config:
        from_attributes = True

# 🔧 NEW: Stitching-related models
class StitchingStatusResponse(BaseModel):
    capture_id: int
    stitching_status: str  # pending, ready, processing, complete, failed
    stitching_progress: int  # 0-100
    video_count: int
    auto_stitch_enabled: bool
    stitching_started_at: Optional[datetime] = None
    stitching_completed_at: Optional[datetime] = None
    stitching_error: Optional[str] = None

    class Config:
        from_attributes = True

class StitchedVideoResponse(BaseModel):
    id: int
    capture_id: int
    project_id: int
    s3_key: str
    s3_url: str
    file_name: str
    file_size: int
    duration_seconds: Optional[float] = None
    resolution_width: Optional[int] = None
    resolution_height: Optional[int] = None
    bitrate: Optional[int] = None
    stitch_type: str
    output_format: str
    quality_settings: Optional[str] = None
    created_at: datetime
    processing_time_seconds: Optional[float] = None
    is_active: bool
    thumbnail_s3_key: Optional[str] = None
    thumbnail_s3_url: Optional[str] = None

    class Config:
        from_attributes = True

class StitchingConfiguration(BaseModel):
    stitch_type: str = Field(default="optflow", description="Stitching algorithm type")
    output_format: str = Field(default="mp4", description="Output video format")
    output_width: int = Field(default=1920, description="Output video width")
    output_height: int = Field(default=960, description="Output video height")
    bitrate: Optional[int] = Field(None, description="Output video bitrate")
    enable_cuda: bool = Field(default=True, description="Enable CUDA acceleration")
    enable_flowstate: bool = Field(default=False, description="Enable flow state")
    enable_stitchfusion: bool = Field(default=True, description="Enable stitch fusion")
    enable_colorplus: bool = Field(default=False, description="Enable color plus")
    enable_denoise: bool = Field(default=False, description="Enable denoise")

# File Models
class FileResponse(BaseModel):
    id: int
    project_id: int
    capture_id: int
    file_name: str
    file_type: str
    file_size: int
    s3_key: str
    s3_url: str
    uploaded_at: datetime

    class Config:
        from_attributes = True

# Directory Models (keeping for S3 structure)
class DirectoryResponse(BaseModel):
    name: str = Field(..., description="Name of the directory")
    path: str = Field(..., description="Full path of the directory")
    type: str = Field(..., description="Type of directory (pictures/videos)")
    project_id: int = Field(..., description="ID of the project this directory belongs to")

    class Config:
        from_attributes = True

# 🔧 FIXED: Enhanced File Upload Response - Updated field names to match S3 manager output
class FileUploadResponse(BaseModel):
    original_filename: str = Field(..., description="Original filename of the uploaded file")
    content_type: str = Field(..., description="MIME type of the file")
    size: int = Field(..., description="File size in bytes")
    s3_key: str = Field(..., description="S3 key/path where file is stored")
    s3_url: str = Field(..., description="Pre-signed URL to access the file")
    
    
    # 🔧 FIXED: Changed field names to match what S3 manager returns
    upload_time_seconds: float = Field(..., description="Total upload time in seconds")  # Was s3_upload_time_seconds
    average_speed_mbps: float = Field(..., description="Upload speed in MB/s")  # Was upload_speed_mbps
    
    # New optional fields for large video handling (backwards compatible)
    upload_method: Optional[str] = Field(None, description="Upload method used (standard, large_video_multipart)")
    is_large_video: Optional[bool] = Field(None, description="Whether this was processed as a large video file")
    parts_count: Optional[int] = Field(None, description="Number of parts used in multipart upload (for large videos)")
    chunk_size_mb: Optional[float] = Field(None, description="Chunk size used in MB (for multipart uploads)")
    
    # Additional timing fields (optional for backward compatibility)
    completion_time_seconds: Optional[float] = Field(None, description="Time spent completing multipart upload")
    total_time_seconds: Optional[float] = Field(None, description="Total processing time including completion")
    
    # 🔧 NEW: Stitching-related fields
    video_count_after_upload: Optional[int] = Field(None, description="Number of videos after this upload")
    auto_stitch_triggered: Optional[bool] = Field(None, description="Whether auto-stitching was triggered")
    
    # 🔧 NEW: Performance and metadata fields
    concurrent_parts: Optional[int] = Field(None, description="Number of concurrent parts used")
    upload_efficiency: Optional[str] = Field(None, description="Upload efficiency rating")
    file_size_gb: Optional[float] = Field(None, description="File size in GB")
    total_upload_time_seconds: Optional[float] = Field(None, description="Total upload time including processing")
    capture_status: Optional[str] = Field(None, description="Capture status after upload")
    total_processing_time_seconds: Optional[float] = Field(None, description="Total processing time")
    performance_metrics: Optional[dict] = Field(None, description="Additional performance metrics")

    class Config:
        from_attributes = True