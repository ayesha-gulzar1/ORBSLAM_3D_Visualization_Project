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
    
    # 🚀 OPTIMIZED: Enhanced file upload settings for large INSV files
    max_file_size: int = 15_000_000_000  # Increased to 15GB for very large INSV files
    upload_timeout_minutes: int = 180    # 3 hours timeout for ultra-large files
    chunk_size_mb: int = 200             # Increased to 200MB chunks for better performance
    
    # 🚀 NEW: Advanced upload optimization settings
    enable_ultra_streaming: bool = True   # Enable ultra-streaming for >5GB files
    max_concurrent_uploads: int = 3       # Maximum concurrent upload jobs
    upload_memory_optimization: bool = True  # Enable memory-optimized uploads
    
    # Insta360 camera file extensions - ONLY THESE ARE ALLOWED
    # .insp files are Insta360 photo files (360-degree photos, sometimes called "spherical photos")
    # .insv files are Insta360 video files (360-degree videos, sometimes called "spherical videos")
    insta360_photo_extensions: list[str] = [".insp"]  # Insta360 photo files
    insta360_video_extensions: list[str] = [".insv"]  # Insta360 video files
   
    # 🔧 ENHANCED: Dynamic SDK path selection based on OS and installation
    insta360_sdk_path: str = None  # Will be set dynamically based on OS
    insta360_temp_dir: Optional[str] = None  # Custom temp directory for processing
    
    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        # Set SDK path based on OS detection
        self._set_sdk_path()
    
    def _set_sdk_path(self):
        """Dynamically set SDK path based on operating system and installation."""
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
            # For other OS (like macOS, Windows), use fallback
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
            # System installation - the path IS the bin directory
            return self.insta360_sdk_path
        else:
            # Project installation - look for MediaSDK/bin structure
            current_dir = os.getcwd()
            bin_path = os.path.join(current_dir, self.insta360_sdk_path, "MediaSDK", "bin")
            bin_path = os.path.normpath(bin_path)
            return bin_path
    
    def get_sdk_lib_path(self) -> str:
        """
        🔧 NEW: Get the SDK library directory path
        
        For system-installed MediaSDK: Returns /usr/lib
        For project SDK: Returns the MediaSDK directory  
        """
        if os.path.isabs(self.insta360_sdk_path):
            # System installation - libraries are in /usr/lib
            return "/usr/lib"
        else:
            # Project installation
            current_dir = os.getcwd()
            lib_path = os.path.join(current_dir, self.insta360_sdk_path, "MediaSDK")
            return os.path.normpath(lib_path)
    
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
