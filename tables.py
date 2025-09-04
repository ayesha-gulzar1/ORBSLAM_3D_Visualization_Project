from sqlalchemy import Column, String, Integer, DateTime, ForeignKey, Boolean, Text, Float
from sqlalchemy import func
from datetime import datetime
from database import Base
from utils.auth_helpers import hash_password
from settings import settings
from sqlalchemy.dialects.postgresql import JSONB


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
    start_point_x = Column(Float, nullable=True)
    start_point_y = Column(Float, nullable=True)
    scale_pixels_per_meter = Column(Float, nullable=True)
    rotation_degrees_offset = Column(Float, nullable=True)
    
    # S3 keys for processed data
    raw_video_s3_key_lens1 = Column(String, nullable=True)
    raw_video_s3_key_lens2 = Column(String, nullable=True)
    processed_path_s3_key = Column(String, nullable=True)

    # Stitching-related fields
    stitching_status = Column(String, default='pending')
    stitching_progress = Column(Integer, default=0)
    stitching_started_at = Column(DateTime(timezone=True), nullable=True)
    stitching_completed_at = Column(DateTime(timezone=True), nullable=True)
    stitching_error = Column(Text, nullable=True)
    video_count = Column(Integer, default=0)
    auto_stitch_enabled = Column(Boolean, default=True)

    # ORB-SLAM3 processing fields with ENHANCED PROGRESS TRACKING
    orbslam_status = Column(String, default='pending')  # pending, processing, completed, failed, skipped
    orbslam_progress = Column(Integer, default=0)  # NEW: Progress percentage 0-100
    orbslam_stage = Column(String, default='initialization')  # NEW: Current processing stage
    orbslam_started_at = Column(DateTime(timezone=True), nullable=True)
    orbslam_completed_at = Column(DateTime(timezone=True), nullable=True)
    orbslam_trajectory = Column(Text, nullable=True)
    orbslam_keyframes = Column(Integer, default=0)
    orbslam_error = Column(Text, nullable=True)
    orbslam_processing_time = Column(Float, nullable=True)
    front_lens_video_s3_key = Column(String, nullable=True)
    orbslam_floor_plan_trajectory = Column(Text, nullable=True)

    # 🔧 NEW: Frame Extraction Fields
    frame_extraction_status = Column(String, default='pending') # pending, processing, complete, failed
    frames_s3_prefix = Column(String, nullable=True) # S3 "folder" for extracted frames
    frame_count = Column(Integer, default=0)
    frame_extraction_error = Column(Text, nullable=True)

    # Enhanced trajectory and output file fields
    trajectory_s3_urls = Column(JSONB, nullable=True)
    trajectory_files_uploaded_at = Column(DateTime(timezone=True), nullable=True)
    trajectory_keyframe_s3_url = Column(String, nullable=True)
    trajectory_camera_s3_url = Column(String, nullable=True)
    trajectory_json_s3_url = Column(String, nullable=True)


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
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)