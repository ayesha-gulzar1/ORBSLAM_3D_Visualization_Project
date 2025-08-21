from sqlalchemy import Column, String, Integer, DateTime, ForeignKey, text, Boolean, Text, Float
from sqlalchemy import func
from datetime import datetime
from database import Base
from utils.auth_helpers import hash_password
from settings import settings

class User(Base):
    __tablename__ = "users"
    
    id = Column(Integer, primary_key=True, index=True)
    email = Column(String, unique=True, index=True)
    password = Column(String)
    is_admin = Column(Boolean, default=False)
    registered_on = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    
    def __init__(self, email: str, password: str):
        self.email = email
        self.password = hash_password(password)
        self.is_admin = (email == settings.admin_email)

class Project(Base):
    __tablename__ = "projects"

    id = Column(Integer, primary_key=True, index=True)
    name = Column(String, index=True)
    description = Column(Text)
    location = Column(String)
    s3_base_path = Column(String)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())

class FloorPlan(Base):
    __tablename__ = "floor_plans"

    id = Column(Integer, primary_key=True, index=True)
    project_id = Column(Integer, ForeignKey("projects.id", ondelete="CASCADE"))
    name = Column(String, index=True)
    description = Column(Text)
    s3_key = Column(String)  # S3 key for floor plan image
    s3_url = Column(String)  # Public URL for floor plan image
    width_pixels = Column(Integer)  # Image width in pixels
    height_pixels = Column(Integer)  # Image height in pixels
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())

class Capture(Base):
    __tablename__ = "captures"

    id = Column(Integer, primary_key=True, index=True)
    project_id = Column(Integer, ForeignKey("projects.id", ondelete="CASCADE"))
    floor_plan_id = Column(Integer, ForeignKey("floor_plans.id", ondelete="SET NULL"), nullable=True)
    name = Column(String, index=True)
    description = Column(Text)
    capture_date = Column(DateTime(timezone=True))
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    
    # Calibration fields for MVP
    status = Column(String, default='pending')  # pending, calibrated, processing, complete, failed
    start_point_x = Column(Float, nullable=True)  # Start point X coordinate on floor plan
    start_point_y = Column(Float, nullable=True)  # Start point Y coordinate on floor plan
    scale_pixels_per_meter = Column(Float, nullable=True)  # Calculated scale from calibration
    rotation_degrees_offset = Column(Float, nullable=True)  # Rotation offset for path alignment
    
    # S3 keys for processed data
    raw_video_s3_key_lens1 = Column(String, nullable=True)  # Raw video lens 1
    raw_video_s3_key_lens2 = Column(String, nullable=True)  # Raw video lens 2
    processed_path_s3_key = Column(String, nullable=True)  # Final processed path JSON

    # 🔧 Stitching-related fields
    stitching_status = Column(String, default='pending')  # pending, ready, processing, complete, failed
    stitching_progress = Column(Integer, default=0)  # 0-100 progress percentage
    stitching_started_at = Column(DateTime(timezone=True), nullable=True)
    stitching_completed_at = Column(DateTime(timezone=True), nullable=True)
    stitching_error = Column(Text, nullable=True)  # Error message if stitching failed
    video_count = Column(Integer, default=0)  # Number of .insv files uploaded
    auto_stitch_enabled = Column(Boolean, default=True)  # Whether auto-stitching is enabled

    # 🎥 NEW: ORB-SLAM3 processing fields
    orbslam_status = Column(String, default='pending')  # pending, processing, completed, failed
    orbslam_started_at = Column(DateTime(timezone=True), nullable=True)  # When ORB-SLAM3 started
    orbslam_completed_at = Column(DateTime(timezone=True), nullable=True)  # When ORB-SLAM3 completed
    orbslam_trajectory = Column(Text, nullable=True)  # JSON string of trajectory data
    orbslam_keyframes = Column(Integer, default=0)  # Number of keyframes detected
    orbslam_error = Column(Text, nullable=True)  # Error message if ORB-SLAM3 failed
    orbslam_processing_time = Column(Float, nullable=True)  # Processing time in seconds
    front_lens_video_s3_key = Column(String, nullable=True)  # S3 key of front lens video used
    orbslam_floor_plan_trajectory = Column(Text, nullable=True)

class StitchedVideo(Base):
    __tablename__ = "stitched_videos"

    id = Column(Integer, primary_key=True, index=True)
    capture_id = Column(Integer, ForeignKey("captures.id", ondelete="CASCADE"))
    project_id = Column(Integer, ForeignKey("projects.id", ondelete="CASCADE"))
    
    # Stitched video information
    s3_key = Column(String)  # S3 key for stitched video
    s3_url = Column(String)  # Public URL for stitched video
    file_name = Column(String)  # Original filename
    file_size = Column(Integer)  # File size in bytes
    duration_seconds = Column(Float, nullable=True)  # Video duration
    resolution_width = Column(Integer, nullable=True)  # Video width
    resolution_height = Column(Integer, nullable=True)  # Video height
    bitrate = Column(Integer, nullable=True)  # Video bitrate
    
    # Stitching configuration
    stitch_type = Column(String, default='optflow')  # optflow, dynamicstitch, aistitch
    output_format = Column(String, default='mp4')  # mp4, mov, etc.
    quality_settings = Column(Text, nullable=True)  # JSON string of quality settings
    
    # Metadata
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    processing_time_seconds = Column(Float, nullable=True)  # Time taken to stitch
    
    # Status tracking
    is_active = Column(Boolean, default=True)  # Whether this is the current stitched video
    thumbnail_s3_key = Column(String, nullable=True)  # Thumbnail image S3 key
    thumbnail_s3_url = Column(String, nullable=True)  # Thumbnail image URL



class ProjectFile(Base):
    __tablename__ = "project_files"
    
    # Primary key and relationships
    id = Column(Integer, primary_key=True, index=True)
    project_id = Column(Integer, ForeignKey("projects.id", ondelete="CASCADE"))
    capture_id = Column(Integer, ForeignKey("captures.id", ondelete="CASCADE"), nullable=True)
    floor_plan_id = Column(Integer, ForeignKey("floor_plans.id", ondelete="CASCADE"), nullable=True)
    
    # File information
    file_name = Column(String)
    file_type = Column(String)
    file_size = Column(Integer)
    s3_key = Column(String)
    s3_url = Column(String)
    
    # Timestamps
    uploaded_at = Column(DateTime(timezone=True), server_default=func.now())
    created_at = Column(DateTime, default=datetime.utcnow)
    uploaded_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)