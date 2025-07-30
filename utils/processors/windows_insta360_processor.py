# utils/processors/windows_insta360_processor.py
import os
import subprocess
import asyncio
from typing import List, Dict, Tuple
import platform
import sys

# Add project root to path
sys.path.append(os.path.dirname(os.path.dirname(os.path.dirname(__file__))))

from utils.processors.base_insta360_processor import BaseInsta360Processor
from settings import settings
from utils.logger import logger

class WindowsInsta360Processor(BaseInsta360Processor):
    """
    Windows-specific implementation of Insta360 video processing and stitching.
    Handles Windows SDK integration and Windows-specific path handling.
    """
    
    def _initialize_os_specific(self):
        """Initialize Windows-specific properties."""
        self.sdk_bin_path = settings.get_sdk_bin_path()
        logger.info(f"Initializing Windows Insta360 Processor")
        logger.info(f"SDK bin path: {self.sdk_bin_path}")
    
    def _verify_sdk_installation(self):
        """Verify Windows SDK installation."""
        try:
            # Check if the SDK binary directory exists
            if not os.path.exists(self.sdk_bin_path):
                logger.warning(f"Windows Insta360 SDK not found at: {self.sdk_bin_path}")
                logger.warning("Please ensure the Windows SDK is properly installed")
                self.sdk_executable = None
                return
            
            # Windows executable names to look for
            possible_executables = [
                "MediaSDKTest.exe",           # For processing pre-recorded files
                "main.exe",                   # Standard name
                "MediaSDK.exe",               # Alternative Windows name
                "insta360_sdk.exe"
            ]
            
            sdk_executable = None
            for exe_name in possible_executables:
                exe_path = os.path.join(self.sdk_bin_path, exe_name)
                if os.path.exists(exe_path) and os.path.isfile(exe_path):
                    sdk_executable = exe_path
                    logger.info(f"Found Windows SDK executable: {sdk_executable}")
                    break
            
            if not sdk_executable:
                # List available files for debugging
                try:
                    files_in_bin = os.listdir(self.sdk_bin_path)
                    logger.warning(f"No recognized Windows executable found. Available files: {files_in_bin}")
                except:
                    logger.warning(f"Cannot list directory: {self.sdk_bin_path}")
                
                self.sdk_executable = None
                return
            
            # Store the found executable
            self.sdk_executable = sdk_executable
            
            # Check for Windows model files
            sdk_model_path = os.path.join(self.sdk_bin_path, "..", "modelfile")
            
            # Check for required model files
            model_files = [
                "ai_stitch_model.ins",
                "ai_stitcher_model_v2.ins", 
                "colorplus_model.ins",
                "deflicker_86ccba0d.ins",
                "defringe_hr_dynamic_7b56e80f.ins",
                "jpg_denoise_9d006262.ins"
            ]
            
            missing_models = []
            for model_file in model_files:
                model_path = os.path.join(sdk_model_path, model_file)
                if not os.path.exists(model_path):
                    missing_models.append(model_file)
            
            if missing_models:
                logger.warning(f"Missing Windows model files: {missing_models}. Some features may not work.")
            else:
                logger.info(f"✅ All Windows model files found in: {sdk_model_path}")
            
            logger.info(f"Windows Insta360 SDK verification completed. Executable: {self.sdk_executable}")
            
        except Exception as e:
            logger.warning(f"Windows SDK verification failed: {str(e)}")
            self.sdk_executable = None
    
    def _get_sdk_configuration(self, base_config: Dict) -> Dict:
        """Get Windows SDK specific configuration."""
        config = base_config.copy() if base_config else {}
        
        # Windows SDK specific defaults
        windows_defaults = {
            'stitch_type': 'optflow',
            'output_width': 1920,
            'output_height': 960,
            'camera_accessory_type': 0
        }
        
        # Merge with provided config
        for key, default_value in windows_defaults.items():
            if key not in config:
                config[key] = default_value
        
        return config
    
    def _build_stitch_command(self, input_paths: List[str], output_path: str, configuration: Dict) -> List[str]:
        """Build Windows-specific stitch command."""
        config = configuration or {}
        output_width = config.get('output_width', 1920)
        output_height = config.get('output_height', 960)
        
        # Windows command structure
        cmd_args = [
            self.sdk_executable,
            "-inputs"
        ] + input_paths + [
            "-output", output_path,
            "-stitch_type", config.get('stitch_type', 'optflow'),
            "-output_size", f"{output_width}x{output_height}",
            "-camera_accessory_type", str(config.get('camera_accessory_type', 0))
        ]
        
        # Add Windows-specific options
        if config.get('bitrate'):
            cmd_args.extend(["-bitrate", str(config['bitrate'])])
        
        # Add model paths for specific stitch types
        if config.get('stitch_type') == 'aistitch':
            model_base = os.path.join(self.sdk_bin_path, "..", "modelfile")
            ai_model = os.path.join(model_base, "ai_stitcher_model_v2.ins")
            if os.path.exists(ai_model):
                cmd_args.extend(["-ai_stitching_model", ai_model])
        
        return cmd_args
    
    async def _try_compile_sdk(self) -> bool:
        """Windows SDK doesn't need compilation - executables are pre-built."""
        logger.info("Windows SDK uses pre-built executables, no compilation needed")
        return False
    
    def _process_paths(self, input_paths: List[str], output_path: str) -> Tuple[List[str], str]:
        """Process and validate Windows file paths."""
        processed_input_paths = []
        
        for path in input_paths:
            # Convert Unix paths to Windows paths
            windows_path = path.replace('/', '\\')
            
            # Verify file exists
            if not os.path.exists(windows_path):
                logger.error(f"Input file not found: {windows_path}")
                raise FileNotFoundError(f"Input file not found: {windows_path}")
            
            file_size = os.path.getsize(windows_path)
            logger.info(f"✅ Found input file: {windows_path} ({file_size / (1024*1024):.2f}MB)")
            processed_input_paths.append(windows_path)
        
        # Convert output path to Windows format
        processed_output_path = output_path.replace('/', '\\')
        
        return processed_input_paths, processed_output_path
    
    def _setup_environment(self) -> Tuple[str, Dict]:
        """Setup Windows environment for SDK execution."""
        working_directory = os.path.dirname(self.sdk_executable)
        env = os.environ.copy()
        env['PATH'] = working_directory + os.pathsep + env.get('PATH', '')
        
        logger.info(f"Windows environment setup:")
        logger.info(f"   Working dir: {working_directory}")
        logger.info(f"   PATH updated with SDK directory")
        
        return working_directory, env
    
    def _get_stitch_types_to_try(self) -> List[str]:
        """Get Windows-specific stitch types to try in order."""
        return ["template", "optflow", "dynamicstitch", "aistitch"]
    
    async def get_windows_sdk_status(self) -> Dict:
        """Get comprehensive Windows SDK status and setup information."""
        status = {
            "os": self.current_os,
            "sdk_available": False,
            "executable_path": None,
            "model_files_available": False,
            "setup_guide": [],
            "errors": []
        }
        
        try:
            # Check if we're on Windows
            if self.current_os != "windows":
                status["errors"].append("Not running on Windows")
                return status
            
            # Check SDK executable
            if hasattr(self, 'sdk_executable') and self.sdk_executable:
                if os.path.exists(self.sdk_executable):
                    status["sdk_available"] = True
                    status["executable_path"] = self.sdk_executable
                    
                    # Get file info
                    stat_info = os.stat(self.sdk_executable)
                    status["executable_size_mb"] = stat_info.st_size / (1024*1024)
                else:
                    status["errors"].append(f"SDK executable not found: {self.sdk_executable}")
            else:
                status["errors"].append("No SDK executable configured")
            
            # Check model files
            model_path = os.path.join(self.sdk_bin_path, "..", "modelfile")
            if os.path.exists(model_path):
                required_models = ["ai_stitcher_model_v2.ins", "colorplus_model.ins", "deflicker_86ccba0d.ins"]
                available_models = []
                for model in required_models:
                    if os.path.exists(os.path.join(model_path, model)):
                        available_models.append(model)
                
                status["available_models"] = available_models
                if len(available_models) >= 2:  # At least 2 models available
                    status["model_files_available"] = True
                else:
                    status["errors"].append(f"Insufficient model files. Available: {available_models}")
            else:
                status["errors"].append("Model files directory not found")
            
            # Generate setup guide
            if not status["sdk_available"]:
                status["setup_guide"].extend([
                    "1. Download and install the Windows Insta360 MediaSDK",
                    "2. Ensure the SDK executable (MediaSDKTest.exe) is in the bin directory",
                    "3. Verify model files are in the modelfile directory"
                ])
            
            if not status["model_files_available"]:
                status["setup_guide"].append("4. Copy model files to the SDK modelfile directory")
            
        except Exception as e:
            status["errors"].append(f"Status check error: {str(e)}")
        
        return status