from pydantic_settings import BaseSettings
from typing import Optional
from dotenv import load_dotenv
import os
import platform

load_dotenv()

class Settings(BaseSettings):
    # Database settings with type annotations - values will come from .env
    db_driver: str = "postgresql"  # Default fallback
    db_instance: str
    db_user: str
    db_password: str
    db_database: str

    # Fixed admin credentials
    admin_email: str = "admin123@gmail.com"  # Change this to your desired email
    admin_password: str = "admin123"  # Change this to your desired password
    admin_token: str = "aibimz_admin_token_123456"  # Change this to your desired token

    # AWS S3 Configuration
    aws_access_key_id: str
    aws_secret_access_key: str
    aws_region: str = "us-east-1"  # Default to us-east-1
    s3_bucket_name: str
    s3_prefix: str = "myprojects/"  # Default prefix for project files
    max_upload_workers: int = 4  # Default number of concurrent upload workers
    
    # File upload settings - RESTRICTED TO INSTA360 FILES ONLY
    max_file_size: int = 10_000_000_000  # Change from 5GB to 10GB
    upload_timeout_minutes: int = 120    # 2 hours timeout
    chunk_size_mb: int = 100             # 100MB chunks for large files
    
    # Insta360 camera file extensions - ONLY THESE ARE ALLOWED
    # .insp files are Insta360 photo files (360-degree photos, sometimes called "spherical photos")
    # .insv files are Insta360 video files (360-degree videos, sometimes called "spherical videos")
    insta360_photo_extensions: list[str] = [".insp"]  # Insta360 photo files
    insta360_video_extensions: list[str] = [".insv"]  # Insta360 video files
   
    # 🔧 ENHANCED: Dynamic SDK path selection based on OS
    insta360_sdk_path: str = None  # Will be set dynamically based on OS
    insta360_temp_dir: Optional[str] = None  # Custom temp directory for processing
    
    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        # Set SDK path based on OS detection
        self._set_sdk_path()
    
    def _set_sdk_path(self):
        """Dynamically set SDK path based on operating system."""
        current_os = platform.system().lower()
        
        if current_os == "windows":
            self.insta360_sdk_path = "sdk"
        elif current_os == "linux":
            # 🔧 LINUX SDK: Enhanced path detection for Linux
            # Check for system installation first
            if os.path.exists("/usr/local/bin/stitcherSDKTest"):
                self.insta360_sdk_path = "/usr/local/bin"
            elif os.path.exists("/usr/bin/stitcherSDKTest"):
                self.insta360_sdk_path = "/usr/bin"
            else:
                # Use project directory
                self.insta360_sdk_path = "linux-sdk"
        else:
            # Default to Windows SDK for other OS (like macOS)
            self.insta360_sdk_path = "sdk"
        
        # Log the detected OS and SDK path
        from utils.logger import logger
        logger.info(f"Detected OS: {current_os}, using SDK path: {self.insta360_sdk_path}")
  
    def is_supported_file_extension(self, filename: str) -> tuple[bool, str]:
        """
        Check if a file extension is supported and return the file category.
        ONLY INSTA360 FILES (.insp and .insv) ARE ALLOWED.
        
        Returns:
            tuple: (is_supported: bool, category: str)
                   category can be: 'insta360_photo', 'insta360_video'
        """
        if not filename:
            return False, ""
            
        extension = filename.lower().split('.')[-1] if '.' in filename else ""
        
        if f".{extension}" in self.insta360_photo_extensions:
            return True, "insta360_photo"
        elif f".{extension}" in self.insta360_video_extensions:
            return True, "insta360_video"
        else:
            return False, ""
    
    def get_sdk_bin_path(self) -> str:
        """Get the SDK bin directory path with better path resolution and OS-specific handling"""
        # 🔧 ENHANCED: Better path handling for different OS and setups
        if os.path.isabs(self.insta360_sdk_path):
            # If absolute path is provided
            bin_path = os.path.join(self.insta360_sdk_path, "MediaSDK", "bin")
        else:
            # If relative path, resolve from current working directory
            current_dir = os.getcwd()
            bin_path = os.path.join(current_dir, self.insta360_sdk_path, "MediaSDK", "bin")
        
        # Normalize the path
        bin_path = os.path.normpath(bin_path)
        return bin_path
    
    def get_temp_dir(self) -> str:
        """Get the temporary directory for processing"""
        if self.insta360_temp_dir:
            temp_path = self.insta360_temp_dir
        else:
            import tempfile
            temp_path = tempfile.gettempdir()
        
        # Create insta360_processing subdirectory
        insta360_temp = os.path.join(temp_path, "insta360_processing")
        os.makedirs(insta360_temp, exist_ok=True)
        return insta360_temp
    
    @property
    def database_url(self) -> str:
        """Constructs and returns the database URL."""
        return f"{self.db_driver}://{self.db_user}:{self.db_password}@{self.db_instance}/{self.db_database}"

    class Config:
        env_file = ".env"
        env_file_encoding = "utf-8"
        extra = "ignore"

settings = Settings()