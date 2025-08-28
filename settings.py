# --- START OF FILE settings.py (Corrected Version) ---

from pydantic_settings import BaseSettings
from typing import Optional, List
from dotenv import load_dotenv
import os
import platform

load_dotenv()


class Settings(BaseSettings):
    # Database settings
    db_driver: str = "postgresql"
    db_instance: str
    db_user: str
    db_password: str
    db_database: str

    # Admin credentials
    admin_email: str = "admin123@gmail.com"
    admin_password: str = "admin123"
    admin_token: str = "aibimz_admin_token_123456"

    # AWS S3 Configuration
    aws_access_key_id: str
    aws_secret_access_key: str
    aws_region: str = "us-east-1"
    s3_bucket_name: str
    s3_prefix: str = "myprojects/"
    max_upload_workers: int = 4

    # File upload settings
    max_file_size: int = 15_000_000_000
    upload_timeout_minutes: int = 360
    chunk_size_mb: int = 200
    enable_ultra_streaming: bool = True
    max_concurrent_uploads: int = 6
    upload_memory_optimization: bool = True

    # Stitching settings
    enable_dynamic_stitching_concurrency: bool = True
    max_stitching_concurrency: int = 8
    min_stitching_concurrency: int = 1
    disable_early_completion_large_files: bool = True
    max_stitching_timeout_hours: int = 48
    silence_timeout_multiplier: float = 0.2
    enable_large_file_mode: bool = True

    # File extensions
    insta360_photo_extensions: List[str] = [".insp"]
    insta360_video_extensions: List[str] = [".insv"]

    # Insta360 SDK settings
    insta360_sdk_path: Optional[str] = None
    insta360_temp_dir: Optional[str] = None
    
    orbslam_base_path: Optional[str] = None
    environment: str = "local_dev"
    orbslam_vocabulary: Optional[str] = None
    orbslam_config: Optional[str] = None
    orbslam_executable: Optional[str] = None
    orbslam_convert_script: Optional[str] = None
    orbslam_available: bool = False
    
    # ORB-SLAM3 timeout configuration
    orbslam_progress_timeout_minutes: int = 180  # 3 hours for progress timeout
    orbslam_overall_timeout_minutes: int = 360   # 6 hours for overall timeout
    orbslam_silent_timeout_minutes: int = 10     # Default 10 minutes for silent timeout
    orbslam_max_retries: int = 2                # Default 2 retries
    orbslam_frames_per_minute_estimate: int = 30  # Conservative frame processing estimate
    # ===================================================================

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        # These methods will now correctly set the DECLARED fields above
        self._set_sdk_path()
        self._setup_orbslam_paths()

    def _set_sdk_path(self):
        """Dynamically set SDK path based on operating system."""
        current_os = platform.system().lower()
        
        if current_os == "linux":
            system_executables = [
                "/usr/bin/MediaSDKTest", "/usr/local/bin/MediaSDKTest", 
                "/usr/bin/stitcherSDKTest", "/usr/local/bin/stitcherSDKTest"
            ]
            
            for exe_path in system_executables:
                if os.path.exists(exe_path) and os.access(exe_path, os.X_OK):
                    self.insta360_sdk_path = os.path.dirname(exe_path)
                    break
            else:
                project_paths = ["linux-sdk/MediaSDK/bin", "linux-sdk/MediaSDK", "linux-sdk"]
                for path in project_paths:
                    full_path = os.path.join(os.getcwd(), path)
                    if os.path.exists(full_path):
                        self.insta360_sdk_path = "linux-sdk"
                        break
                else:
                    self.insta360_sdk_path = "linux-sdk"
        else:
            self.insta360_sdk_path = "sdk"
        
        try:
            from utils.logger import logger
            logger.info(f"🔧 DETECTED OS: {current_os}")
            logger.info(f"🔧 USING SDK PATH: {self.insta360_sdk_path}")
        except ImportError:
            print(f"🔧 DETECTED OS: {current_os}, using SDK path: {self.insta360_sdk_path}")

    def _setup_orbslam_paths(self):
        """Setup ORB-SLAM3 paths based on environment detection."""
        current_user = os.environ.get('USER', '')
        hostname = platform.node()
        
        if current_user == 'ubuntu' or 'ip-' in hostname:
            self.environment = "ubuntu_server"
            self.orbslam_base_path = "/home/ubuntu/my-project/dependencies/ORB_SLAM3"
        else:
            self.environment = "local_dev"
            self.orbslam_base_path = None
        
        if self.orbslam_base_path and os.path.exists(self.orbslam_base_path):
            self.orbslam_vocabulary = f"{self.orbslam_base_path}/Vocabulary/ORBvoc.txt"
            
            # CORRECTED: Use your actual Insta360_X3.yaml config file
            self.orbslam_config = f"{self.orbslam_base_path}/Insta360_X3.yaml"
            
            self.orbslam_executable = f"{self.orbslam_base_path}/Examples/Monocular/mono_euroc"
            self.orbslam_convert_script = f"{self.orbslam_base_path}/convert_trajectory.py"
            
            # Verify the config file exists
            if os.path.exists(self.orbslam_config):
                print(f"✅ Using Insta360_X3.yaml config file: {self.orbslam_config}")
                self.orbslam_available = True
            else:
                print(f"❌ Insta360_X3.yaml config file not found: {self.orbslam_config}")
                print(f"❌ Please ensure Insta360_X3.yaml exists in ORB-SLAM3 directory")
                self.orbslam_available = False
        else:
            self.orbslam_vocabulary = None
            self.orbslam_config = None
            self.orbslam_executable = None
            self.orbslam_convert_script = None
            self.orbslam_available = False
        
        print(f"🔧 Environment detected: {self.environment}")
        print(f"🔧 ORB-SLAM3 available: {self.orbslam_available}")
        if self.orbslam_available:
            print(f"🔧 ORB-SLAM3 path: {self.orbslam_base_path}")
            print(f"🔧 Config file: {self.orbslam_config}")
        else:
            print("⚠️ ORB-SLAM3 not available on this environment")

    def is_supported_file_extension(self, filename: str) -> tuple[bool, str]:
        """Check if a file extension is supported."""
        if not filename:
            return False, ""
        extension = f".{filename.lower().split('.')[-1]}" if '.' in filename else ""
        if extension in self.insta360_photo_extensions:
            return True, "insta360_photo"
        elif extension in self.insta360_video_extensions:
            return True, "insta360_video"
        else:
            return False, ""

    def get_sdk_bin_path(self) -> str:
        """Get the SDK bin directory path."""
        if os.path.isabs(self.insta360_sdk_path):
            return self.insta360_sdk_path
        else:
            return os.path.normpath(os.path.join(os.getcwd(), self.insta360_sdk_path, "MediaSDK", "bin"))

    def get_sdk_lib_path(self) -> str:
        """Get the SDK library directory path."""
        if os.path.isabs(self.insta360_sdk_path):
            return "/usr/lib"
        else:
            return os.path.normpath(os.path.join(os.getcwd(), self.insta360_sdk_path, "MediaSDK"))

    def get_temp_dir(self) -> str:
        """Get the temporary directory for processing."""
        temp_path = self.insta360_temp_dir or __import__('tempfile').gettempdir()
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
