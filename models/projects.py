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




# Enhanced File Upload Response (backwards compatible with new large video fields)
class FileUploadResponse(BaseModel):
    original_filename: str = Field(..., description="Original filename of the uploaded file")
    content_type: str = Field(..., description="MIME type of the file")
    size: int = Field(..., description="File size in bytes")
    s3_key: str = Field(..., description="S3 key/path where file is stored")
    s3_url: str = Field(..., description="Pre-signed URL to access the file")
    upload_time_seconds: float = Field(..., description="Total upload time in seconds")
    s3_upload_time_seconds: float = Field(..., description="Time spent uploading to S3 in seconds")
    upload_speed_mbps: float = Field(..., description="Upload speed in MB/s")
    
    # New optional fields for large video handling (backwards compatible)
    upload_method: Optional[str] = Field(None, description="Upload method used (standard, large_video_multipart)")
    is_large_video: Optional[bool] = Field(None, description="Whether this was processed as a large video file")
    parts_count: Optional[int] = Field(None, description="Number of parts used in multipart upload (for large videos)")
    chunk_size_mb: Optional[float] = Field(None, description="Chunk size used in MB (for multipart uploads)")

    class Config:
        from_attributes = True
        
        
        