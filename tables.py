from sqlalchemy import Column, String, Integer, DateTime, ForeignKey, text, Boolean, Text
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
    description = Column(Text)  # Added description field
    location = Column(String)
    s3_base_path = Column(String)  # Base S3 path for this project (projects/{id}/)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())

class Capture(Base):
    __tablename__ = "captures"

    id = Column(Integer, primary_key=True, index=True)
    project_id = Column(Integer, ForeignKey("projects.id", ondelete="CASCADE"))
    name = Column(String, index=True)
    description = Column(Text)
    capture_date = Column(DateTime(timezone=True))
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    

class ProjectFile(Base):
    __tablename__ = "project_files"

    id = Column(Integer, primary_key=True, index=True)
    project_id = Column(Integer, ForeignKey("projects.id", ondelete="CASCADE"))
    capture_id = Column(Integer, ForeignKey("captures.id", ondelete="CASCADE"))  # Link to capture
    file_name = Column(String)  # Original file name
    file_type = Column(String)  # MIME type
    file_size = Column(Integer)  # Size in bytes
    s3_key = Column(String)  # Full S3 key including prefix
    s3_url = Column(String)  # Pre-signed URL or direct S3 URL
    uploaded_at = Column(DateTime(timezone=True), server_default=func.now())
   