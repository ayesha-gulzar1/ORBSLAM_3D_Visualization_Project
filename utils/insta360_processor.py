import os
import subprocess
import tempfile
import json
import time
import logging
from typing import List, Dict, Optional, Tuple
from datetime import datetime
import asyncio
from concurrent.futures import ThreadPoolExecutor
import boto3
from botocore.exceptions import ClientError
import platform
import re
import threading
import queue

from settings import settings
from utils.logger import logger
from utils.s3_helpers import s3_manager

class ProgressMonitor:
    """Helper class to monitor and update stitching progress in real-time."""
    
    def __init__(self):
        self.progress_patterns = [
            r'progress:\s*(\d+)%',           # "progress: 45%"
            r'(\d+)%\s*complete',            # "45% complete"
            r'Processing:\s*(\d+)/(\d+)',    # "Processing: 5/10"
            r'Frame\s*(\d+)\s*of\s*(\d+)',   # "Frame 150 of 300"
        ]
    
    def extract_progress(self, output_line: str) -> Optional[int]:
        """Extract progress percentage from SDK output line."""
        output_lower = output_line.lower()
        
        # 🔧 LINUX SDK: Enhanced progress patterns for Linux SDK output
        linux_progress_patterns = [
            r'process\s*=\s*(\d+)%',           # "process = 45%"
            r'progress:\s*(\d+)%',             # "progress: 45%"
            r'stitch_progress:\s*(\d+)%',      # "stitch_progress: 45%"
            r'(\d+)%\s*complete',              # "45% complete"
            r'Processing:\s*(\d+)/(\d+)',      # "Processing: 5/10"
            r'Frame\s*(\d+)\s*of\s*(\d+)',     # "Frame 150 of 300"
        ]
        
        # Combine Windows and Linux patterns
        all_patterns = self.progress_patterns + linux_progress_patterns
        
        for pattern in all_patterns:
            match = re.search(pattern, output_lower, re.IGNORECASE)
            if match:
                if len(match.groups()) == 1:
                    # Direct percentage match
                    return min(int(match.group(1)), 100)
                elif len(match.groups()) == 2:
                    # Fraction match (current/total)
                    current = int(match.group(1))
                    total = int(match.group(2))
                    if total > 0:
                        return min(int((current / total) * 100), 100)
        
        return None
    
    async def update_capture_progress(self, capture_id: int, progress: int, status: str = None):
        """Update capture progress in database."""
        try:
            from database import get_db
            from tables import Capture
            
            db = next(get_db())
            capture = db.query(Capture).filter(Capture.id == capture_id).first()
            if capture:
                capture.stitching_progress = progress
                if status:
                    capture.stitching_status = status
                db.commit()
                logger.info(f"Updated capture {capture_id} progress: {progress}%")
        except Exception as e:
            logger.error(f"Failed to update progress for capture {capture_id}: {str(e)}")

# Initialize progress monitor
progress_monitor = ProgressMonitor()

class Insta360Processor:
    """
    Handles Insta360 video processing and stitching using the MediaSDK.
    Supports both Windows and Linux SDKs.
    """
    
    def __init__(self):
        self.sdk_bin_path = settings.get_sdk_bin_path()
        self.temp_dir = settings.get_temp_dir()
        self.executor = ThreadPoolExecutor(max_workers=2)  # Limit concurrent processing
        self.current_os = platform.system().lower()
        
        # Verify SDK installation
        self._verify_sdk_installation()
       
    def _verify_sdk_installation(self):
        """Verify that the Insta360 MediaSDK is properly installed."""
        try:
            # Check if the SDK binary directory exists
            if not os.path.exists(self.sdk_bin_path):
                logger.warning(f"Insta360 SDK not found at: {self.sdk_bin_path}")
                
                # 🔧 ENHANCED: Provide specific guidance for Linux users
                if self.current_os == "linux":
                    logger.warning("For Linux SDK, you need to:")
                    logger.warning("1. Install the SDK package: sudo dpkg -i libMediaSDK-dev-3.0.1.2-20250418_153137-amd64.deb")
                    logger.warning("2. Or compile from source: g++ main.cc -std=c++11 -lMediaSDK -o testSDKDemo")
                    logger.warning("3. Make sure the compiled executable is in the SDK bin directory")
                
                logger.warning("Stitching functionality will not be available")
                self.sdk_executable = None
                return
            
            # 🔧 ENHANCED: Check for OS-specific executables with Linux SDK support
            if self.current_os == "windows":
                possible_executables = [
                    "MediaSDKTest.exe",           # For processing pre-recorded files
                    "main.exe",                   # Standard name
                    "MediaSDK.exe",               # Alternative Windows name
                    "insta360_sdk.exe"
                ]
            elif self.current_os == "linux":
                # 🔧 LINUX SDK: Enhanced executable detection for Linux
                possible_executables = [
                    "stitcherSDKTest",            # Main Linux SDK executable (after installation)
                    "testSDKDemo",                # Compiled from main.cc example
                    "MediaSDKTest",               # Linux executable
                    "main",                       # Standard Linux name
                    "MediaSDK",                   # Alternative Linux name
                    "insta360_sdk",               # Generic name
                    "stitcher",                   # Linux stitcher executable
                    "realtime_stitcher_demo",     # From Linux SDK example
                    "CameraSDKTest"               # From CameraSDK-2.0.2
                ]
                
                # 🔧 LINUX SDK: Also check for compiled executables in project directory
                project_linux_sdk_path = os.path.join(os.getcwd(), "linux-sdk")
                if os.path.exists(project_linux_sdk_path):
                    # Check CameraSDK bin directory
                    camera_sdk_bin = os.path.join(project_linux_sdk_path, "CameraSDK-2.0.2", "bin")
                    if os.path.exists(camera_sdk_bin):
                        possible_executables.insert(0, os.path.join(camera_sdk_bin, "CameraSDKTest"))
                    
                    # Check if we need to compile the example
                    example_dir = os.path.join(project_linux_sdk_path, "MediaSDK-3.0.1", "example")
                    if os.path.exists(example_dir):
                        compiled_exe = os.path.join(example_dir, "testSDKDemo")
                        if os.path.exists(compiled_exe):
                            possible_executables.insert(0, compiled_exe)
                        else:
                            logger.info("Linux SDK example found but not compiled. You can compile it with:")
                            logger.info(f"cd {example_dir} && g++ main.cc -std=c++11 -lMediaSDK -o testSDKDemo")
            else:
                # Default to Windows executables for other OS
                possible_executables = [
                    "MediaSDKTest.exe",
                    "main.exe",
                    "MediaSDK.exe",
                    "insta360_sdk.exe"
                ]
            
            sdk_executable = None
            for exe_name in possible_executables:
                exe_path = os.path.join(self.sdk_bin_path, exe_name)
                if os.path.exists(exe_path) and os.path.isfile(exe_path):
                    sdk_executable = exe_path
                    logger.info(f"Found SDK executable: {sdk_executable}")
                    break
            
            if not sdk_executable:
                # List available files in the directory for debugging
                try:
                    files_in_bin = os.listdir(self.sdk_bin_path)
                    logger.warning(f"No recognized executable found. Available files in {self.sdk_bin_path}: {files_in_bin}")
                    
                    # 🔧 ENHANCED: Provide specific guidance for Linux users
                    if self.current_os == "linux":
                        logger.warning("For Linux, you may need to:")
                        logger.warning("1. Install the SDK: sudo dpkg -i libMediaSDK-dev-3.0.1.2-20250418_153137-amd64.deb")
                        logger.warning("2. Or compile the example: cd linux-sdk/MediaSDK-3.0.1/example && g++ main.cc -std=c++11 -lMediaSDK -o testSDKDemo")
                        logger.warning("3. Copy the compiled executable to the bin directory")
                        
                except:
                    logger.warning(f"No executable found and cannot list directory: {self.sdk_bin_path}")
                
                # 🔧 TEMPORARY: Don't raise error, just warn and disable stitching
                logger.warning("Stitching functionality will not be available until SDK executable is configured")
                self.sdk_executable = None
                return
            
            # Store the found executable
            self.sdk_executable = sdk_executable
            
            # 🔧 LINUX SDK: Enhanced model file detection for Linux
            if self.current_os == "linux":
                # Check for model files in project Linux SDK directory first
                project_model_path = os.path.join(os.getcwd(), "linux-sdk", "MediaSDK-3.0.1", "modelfile")
                if os.path.exists(project_model_path):
                    sdk_model_path = project_model_path
                    logger.info(f"Using Linux SDK model files from: {sdk_model_path}")
                else:
                    # Fallback to SDK installation directory
                    sdk_model_path = os.path.join(self.sdk_bin_path, "..", "modelfile")
            else:
                # Windows model path
                sdk_model_path = os.path.join(self.sdk_bin_path, "..", "modelfile")
            
            # Check for required model files
            model_files = [
                "ai_stitch_model.ins",
                "ai_stitcher_model_v2.ins", 
                "ai_stitch_6d6b9d97.ins",      # 🔧 LINUX SDK: Additional Linux model
                "colorplus_model.ins",
                "deflicker_86ccba0d.ins",
                "defringe_hr_dynamic_7b56e80f.ins",
                "defringe_lr_dynamic_e28c1212.ins",  # 🔧 LINUX SDK: Additional Linux model
                "jpg_denoise_9d006262.ins"
            ]
            
            missing_models = []
            for model_file in model_files:
                model_path = os.path.join(sdk_model_path, model_file)
                if not os.path.exists(model_path):
                    missing_models.append(model_file)
                    logger.warning(f"Model file not found: {model_path}")
            
            if missing_models:
                logger.warning(f"Missing model files: {missing_models}. Some features may not work.")
            else:
                logger.info(f"✅ All model files found in: {sdk_model_path}")
            
            logger.info(f"Insta360 SDK verification completed. Executable: {self.sdk_executable}")
            
        except Exception as e:
            logger.warning(f"SDK verification failed: {str(e)}")
            logger.warning("Stitching functionality will not be available")
            self.sdk_executable = None
    
    async def download_videos_for_stitching(self, capture_id: int, project_id: int) -> Tuple[List[str], str]:
        """
        Download .insv videos from S3 to local temp directory for stitching.
        
        Args:
            capture_id: The capture ID
            project_id: The project ID
            
        Returns:
            Tuple of (local_file_paths, temp_directory)
        """
        try:
            # Create temp directory for this stitching job
            temp_dir = os.path.join(self.temp_dir, f"stitch_{capture_id}_{int(time.time())}")
            os.makedirs(temp_dir, exist_ok=True)
            
            # Get all .insv files for this capture
            from database import get_db
            from tables import ProjectFile
            
            db = next(get_db())
            video_files = db.query(ProjectFile).filter(
                ProjectFile.capture_id == capture_id,
                ProjectFile.file_type.like('%video%'),
                ProjectFile.file_name.like('%.insv')
            ).all()
            
            if len(video_files) < 2:
                raise ValueError(f"Need at least 2 .insv files for stitching, found: {len(video_files)}")
            
            logger.info(f"Downloading {len(video_files)} videos for stitching capture {capture_id}")
            
            # Download files to temp directory
            local_paths = []
            for i, file in enumerate(video_files):
                local_path = os.path.join(temp_dir, f"video_{i+1}.insv")
                
                # Download from S3
                await s3_manager.download_file_to_local(file.s3_key, local_path)
                local_paths.append(local_path)
                
                logger.info(f"Downloaded {file.file_name} to {local_path}")
            
            return local_paths, temp_dir
            
        except Exception as e:
            logger.error(f"Error downloading videos for stitching: {str(e)}")
            raise
    
    def _get_linux_sdk_configuration(self, base_config: Dict) -> Dict:
        """Get Linux SDK specific configuration with proper defaults."""
        config = base_config.copy() if base_config else {}
        
        # Linux SDK specific defaults
        linux_defaults = {
            'stitch_type': 'optflow',
            'output_width': 1920,
            'output_height': 960,
            'enable_cuda': True,
            'enable_stitchfusion': True,
            'enable_flowstate': False,
            'enable_colorplus': False,
            'enable_denoise': False,
            'enable_deflicker': False,
            'camera_accessory_type': 0
        }
        
        # Merge with provided config
        for key, default_value in linux_defaults.items():
            if key not in config:
                config[key] = default_value
        
        return config
    
    def _build_stitch_command(self, input_paths: List[str], output_path: str, configuration: Dict) -> List[str]:
        """Build the appropriate command for stitching based on OS and SDK."""
        config = configuration or {}
        output_width = config.get('output_width', 1920)
        output_height = config.get('output_height', 960)
        
        if self.current_os == "windows":
            # Windows command structure
            cmd_args = [
                self.sdk_executable,
                "-inputs"
            ] + input_paths + [
                "-output", output_path,
                "-stitch_type", config.get('stitch_type', 'optflow'),
                "-output_size", f"{output_width}x{output_height}",
                "-camera_accessory_type", "0"
            ]
        elif self.current_os == "linux":
            # 🔧 LINUX SDK: Enhanced Linux command structure based on main.cc analysis
            cmd_args = [
                self.sdk_executable,
                "-inputs"
            ] + input_paths + [
                "-output", output_path,
                "-stitch_type", config.get('stitch_type', 'optflow'),
                "-output_size", f"{output_width}x{output_height}",
                "-camera_accessory_type", "0"
            ]
            
            # 🔧 LINUX SDK: Add Linux-specific options based on main.cc
            if config.get('enable_cuda', True):
                # CUDA is enabled by default, no need to add flag
                pass
            else:
                cmd_args.append("-disable_cuda")
            
            if config.get('enable_stitchfusion', True):
                cmd_args.append("-enable_stitchfusion")
            
            if config.get('enable_flowstate', False):
                cmd_args.append("-enable_flowstate")
            
            if config.get('enable_colorplus', False):
                cmd_args.append("-enable_colorplus")
                # Add colorplus model path if available
                colorplus_model = os.path.join(os.getcwd(), "linux-sdk", "MediaSDK-3.0.1", "modelfile", "colorplus_model.ins")
                if os.path.exists(colorplus_model):
                    cmd_args.extend(["-colorplus_model", colorplus_model])
            
            if config.get('enable_denoise', False):
                cmd_args.append("-enable_denoise")
                # Add denoise model path if available
                denoise_model = os.path.join(os.getcwd(), "linux-sdk", "MediaSDK-3.0.1", "modelfile", "jpg_denoise_9d006262.ins")
                if os.path.exists(denoise_model):
                    cmd_args.extend(["-image_denoise_model", denoise_model])
            
            if config.get('enable_deflicker', False):
                cmd_args.append("-enable_deflicker")
                # Add deflicker model path if available
                deflicker_model = os.path.join(os.getcwd(), "linux-sdk", "MediaSDK-3.0.1", "modelfile", "deflicker_86ccba0d.ins")
                if os.path.exists(deflicker_model):
                    cmd_args.extend(["-deflicker_model", deflicker_model])
            
            # Add AI stitching model if using aistitch
            if config.get('stitch_type') == 'aistitch':
                ai_model = os.path.join(os.getcwd(), "linux-sdk", "MediaSDK-3.0.1", "modelfile", "ai_stitcher_v2.ins")
                if os.path.exists(ai_model):
                    cmd_args.extend(["-ai_stitching_model", ai_model])
            
            # Add bitrate if specified
            if config.get('bitrate'):
                cmd_args.extend(["-bitrate", str(config['bitrate'])])
        else:
            # Default to Windows structure
            cmd_args = [
                self.sdk_executable,
                "-inputs"
            ] + input_paths + [
                "-output", output_path,
                "-stitch_type", config.get('stitch_type', 'optflow'),
                "-output_size", f"{output_width}x{output_height}",
                "-camera_accessory_type", "0"
            ]
        
        return cmd_args

    # Add this to insta360_processor.py
    async def validate_linux_sdk_setup(self) -> Dict:
        """Validate Linux SDK setup and dependencies."""
        validation_results = {
            "sdk_executable": False,
            "model_files": False,
            "compilation_ready": False,
            "errors": []
        }
        
        try:
            # Check if SDK executable exists
            if hasattr(self, 'sdk_executable') and self.sdk_executable and os.path.exists(self.sdk_executable):
                validation_results["sdk_executable"] = True
            else:
                validation_results["errors"].append("SDK executable not found")
            
            # Check model files
            model_path = os.path.join(os.getcwd(), "linux-sdk", "MediaSDK-3.0.1", "modelfile")
            if os.path.exists(model_path):
                required_models = ["ai_stitcher_v2.ins", "colorplus_model.ins"]
                missing_models = []
                for model in required_models:
                    if not os.path.exists(os.path.join(model_path, model)):
                        missing_models.append(model)
                
                if not missing_models:
                    validation_results["model_files"] = True
                else:
                    validation_results["errors"].append(f"Missing model files: {missing_models}")
            else:
                validation_results["errors"].append("Model files directory not found")
            
            # Check if compilation is possible
            example_dir = os.path.join(os.getcwd(), "linux-sdk", "MediaSDK-3.0.1", "example")
            if os.path.exists(os.path.join(example_dir, "main.cc")):
                validation_results["compilation_ready"] = True
            else:
                validation_results["errors"].append("SDK source files not found for compilation")
            
        except Exception as e:
            validation_results["errors"].append(f"Validation error: {str(e)}")
        
        return validation_results
    
    async def validate_insv_files(self, file_paths: List[str]) -> Dict:
        """Validate .insv files before stitching."""
        validation_results = []
        
        for path in file_paths:
            try:
                # Check file size
                size = os.path.getsize(path)
                if size < 1024 * 1024:  # Less than 1MB
                    validation_results.append(f"File too small: {path}")
                    continue
                    
                # Check file header (basic validation)
                with open(path, 'rb') as f:
                    header = f.read(16)
                    if not header.startswith(b'INSP'):  # Check for INSP header
                        validation_results.append(f"Invalid INSV header: {path}")
                        
            except Exception as e:
                validation_results.append(f"Cannot read file {path}: {str(e)}")
        
        return {
            "valid": len(validation_results) == 0,
            "errors": validation_results
        }
    async def stitch_videos(self, 
                        input_paths: List[str], 
                        output_path: str,
                        configuration: Dict = None,
                        capture_id: int = None) -> Dict:  # Add capture_id parameter
        """Stitch Insta360 videos using the MediaSDK with real-time progress monitoring."""
        try:
            if not hasattr(self, 'sdk_executable') or self.sdk_executable is None:
                # 🔧 LINUX SDK: Try to compile example if on Linux and no executable found
                if self.current_os == "linux":
                    logger.info("No Linux SDK executable found, attempting to compile example...")
                    if await self.compile_linux_sdk_example():
                        # Re-verify SDK installation after compilation
                        self._verify_sdk_installation()
                        if not hasattr(self, 'sdk_executable') or self.sdk_executable is None:
                            return {"success": False, "error": "Linux SDK compilation succeeded but executable still not found", "processing_time_seconds": 0}
                    else:
                        return {"success": False, "error": "Linux SDK compilation failed", "processing_time_seconds": 0}
                else:
                    return {"success": False, "error": "SDK not available", "processing_time_seconds": 0}
            
            # 🔧 LINUX SDK: Use Linux-specific configuration
            if self.current_os == "linux":
                config = self._get_linux_sdk_configuration(configuration)
            else:
                config = configuration or {}
            
            # 🔧 ENHANCED: OS-specific path handling
            if self.current_os == "windows":
                # Convert Unix paths to Windows paths and verify files exist
                processed_input_paths = []
                for path in input_paths:
                    # Convert Unix path to Windows path
                    windows_path = path.replace('/', '\\')
                    
                    # Verify file exists
                    if not os.path.exists(windows_path):
                        logger.error(f"Input file not found: {windows_path}")
                        return {
                            "success": False,
                            "error": f"Input file not found: {windows_path}",
                            "processing_time_seconds": 0
                        }
                    else:
                        file_size = os.path.getsize(windows_path)
                        logger.info(f"✅ Found input file: {windows_path} ({file_size / (1024*1024):.2f}MB)")
                        processed_input_paths.append(windows_path)
                
                # Convert output path to Windows format
                processed_output_path = output_path.replace('/', '\\')
            else:
                # Linux/Unix paths - keep as is
                processed_input_paths = []
                for path in input_paths:
                    if not os.path.exists(path):
                        logger.error(f"Input file not found: {path}")
                        return {
                            "success": False,
                            "error": f"Input file not found: {path}",
                            "processing_time_seconds": 0
                        }
                    else:
                        file_size = os.path.getsize(path)
                        logger.info(f"✅ Found input file: {path} ({file_size / (1024*1024):.2f}MB)")
                        processed_input_paths.append(path)
                
                processed_output_path = output_path
            
            # Ensure output directory exists
            output_dir = os.path.dirname(processed_output_path)
            if not os.path.exists(output_dir):
                os.makedirs(output_dir, exist_ok=True)
                logger.info(f"Created output directory: {output_dir}")
            
            # Try all stitch types until one works
            stitch_types_to_try = ["template", "optflow", "dynamicstitch", "aistitch"]
            
            # 🔧 LINUX SDK: Enhanced working directory and environment setup
            if self.current_os == "linux":
                # For Linux, set working directory to the SDK example directory for model file access
                if "linux-sdk" in self.sdk_executable:
                    working_directory = os.path.join(os.getcwd(), "linux-sdk", "MediaSDK-3.0.1", "example")
                else:
                    working_directory = os.path.dirname(self.sdk_executable)
                
                env = os.environ.copy()
                # Add SDK library path to LD_LIBRARY_PATH
                sdk_lib_path = os.path.join(os.getcwd(), "linux-sdk", "MediaSDK-3.0.1")
                if os.path.exists(sdk_lib_path):
                    current_ld_path = env.get('LD_LIBRARY_PATH', '')
                    env['LD_LIBRARY_PATH'] = f"{sdk_lib_path}:{current_ld_path}" if current_ld_path else sdk_lib_path
                
                # Add working directory to PATH
                env['PATH'] = working_directory + os.pathsep + env.get('PATH', '')
            else:
                # Windows setup
                working_directory = os.path.dirname(self.sdk_executable)
                env = os.environ.copy()
                env['PATH'] = working_directory + os.pathsep + env.get('PATH', '')
            
            start_time = time.time()
            
            for attempt, stitch_type in enumerate(stitch_types_to_try, 1):
                logger.info(f"🔄 Attempt {attempt}: Trying stitch_type = {stitch_type}")
                
                # Update progress - starting attempt
                if capture_id:
                    await progress_monitor.update_capture_progress(
                        capture_id, 
                        (attempt - 1) * 25,  # 0%, 25%, 50%, 75% for each attempt
                        "processing"
                    )
                
                # Update configuration with current stitch type
                current_config = config.copy()
                current_config['stitch_type'] = stitch_type
                
                # Build command based on OS
                cmd_args = self._build_stitch_command(processed_input_paths, processed_output_path, current_config)
                
                logger.info(f"Command: {' '.join(cmd_args)}")
                
                try:
                    # Run command
                    process = await asyncio.get_event_loop().run_in_executor(
                        self.executor,
                        lambda: subprocess.Popen(cmd_args, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, cwd=working_directory, env=env)
                    )
                    
                    # Monitor output with progress tracking
                    stdout_lines = []
                    stderr_lines = []
                    last_progress = 0
                    
                    while True:
                        output = process.stdout.readline()
                        error_output = process.stderr.readline()
                        
                        if output == '' and error_output == '' and process.poll() is not None:
                            break
                            
                        if output:
                            stdout_lines.append(output.strip())
                            logger.info(f"SDK: {output.strip()}")
                            
                            # 🔧 ENHANCED: Real-time progress extraction and database update
                            if capture_id:
                                extracted_progress = progress_monitor.extract_progress(output)
                                if extracted_progress is not None and extracted_progress > last_progress:
                                    # Add base progress for current attempt
                                    total_progress = ((attempt - 1) * 25) + (extracted_progress * 0.25)
                                    total_progress = min(int(total_progress), 95)  # Cap at 95% until completion
                                    
                                    await progress_monitor.update_capture_progress(capture_id, total_progress)
                                    last_progress = extracted_progress
                        
                        if error_output:
                            stderr_lines.append(error_output.strip())
                            if "ErrorCode:" in error_output:
                                logger.warning(f"SDK Error: {error_output.strip()}")
                            elif "No such file" in error_output:
                                logger.error(f"File not found: {error_output.strip()}")
                    
                    return_code = process.wait()
                    processing_time = time.time() - start_time
                    
                    logger.info(f"Attempt {attempt} completed with return code: {return_code}")
                    
                    # Check success - file exists and has content
                    if return_code == 0 and os.path.exists(processed_output_path) and os.path.getsize(processed_output_path) > 0:
                        file_size = os.path.getsize(processed_output_path)
                        logger.info(f"✅ SUCCESS! Stitch type '{stitch_type}' worked! Output: {file_size / (1024*1024):.2f}MB")
                        
                        # Update to 100% progress on success
                        if capture_id:
                            await progress_monitor.update_capture_progress(capture_id, 100)
                        
                        return {
                            "success": True,
                            "output_path": processed_output_path,
                            "file_size": file_size,
                            "processing_time_seconds": processing_time,
                            "configuration": config,
                            "stitch_type_used": stitch_type,
                            "attempt_number": attempt,
                            "stdout_lines": stdout_lines[-10:],
                            "stderr_lines": stderr_lines[-5:]
                        }
                    else:
                        logger.warning(f"❌ Attempt {attempt} failed:")
                        logger.warning(f"   Return code: {return_code}")
                        logger.warning(f"   Output exists: {os.path.exists(processed_output_path)}")
                        if os.path.exists(processed_output_path):
                            logger.warning(f"   Output size: {os.path.getsize(processed_output_path)} bytes")
                        
                        # Show key errors
                        error_lines = [line for line in stderr_lines if "ErrorCode:" in line or "error:" in line.lower()]
                        if error_lines:
                            logger.warning(f"   Key errors: {'; '.join(error_lines[:2])}")
                        
                        continue
                        
                except Exception as e:
                    logger.error(f"Attempt {attempt} exception: {str(e)}")
                    continue
            
            # All attempts failed - update progress to failed
            if capture_id:
                await progress_monitor.update_capture_progress(capture_id, 0, "failed")
            
            processing_time = time.time() - start_time
            final_error = f"All {len(stitch_types_to_try)} stitch types failed."
            
            return {
                "success": False,
                "error": final_error,
                "processing_time_seconds": processing_time,
                "attempts_made": len(stitch_types_to_try),
                "last_stderr": stderr_lines[-5:] if 'stderr_lines' in locals() else [],
                "last_stdout": stdout_lines[-5:] if 'stdout_lines' in locals() else []
            }
            
        except Exception as e:
            # Update progress to failed on exception
            if capture_id:
                await progress_monitor.update_capture_progress(capture_id, 0, "failed")
            
            return {
                "success": False,
                "error": str(e),
                "processing_time_seconds": time.time() - start_time if 'start_time' in locals() else 0
            }

    async def upload_stitched_video(self, 
                                   local_path: str, 
                                   capture_id: int, 
                                   project_id: int,
                                   stitch_type: str = "optflow") -> Dict:
        """
        Upload stitched video to S3 and create database record.
        
        Args:
            local_path: Local path to stitched video file
            capture_id: Capture ID
            project_id: Project ID
            stitch_type: Type of stitching used
            
        Returns:
            Dictionary with upload results
        """
        try:
            # Generate S3 key for stitched video
            timestamp = int(time.time())
            filename = f"stitched_video_{capture_id}_{timestamp}.mp4"
            s3_key = f"{settings.s3_prefix}{project_id}/captures/{capture_id}/stitched/{filename}"
            
            # Upload to S3
            logger.info(f"Uploading stitched video to S3: {s3_key}")
            
            with open(local_path, 'rb') as f:
                upload_result = await s3_manager.upload_file_object(
                    f.read(), s3_key, "video/mp4"
                )
            
            if not upload_result:
                raise RuntimeError("Failed to upload stitched video to S3")
            
            # Get file size
            file_size = os.path.getsize(local_path)
            
            # Create database record
            from database import get_db
            from tables import StitchedVideo
            
            db = next(get_db())
            
            # Deactivate previous stitched videos for this capture
            db.query(StitchedVideo).filter(
                StitchedVideo.capture_id == capture_id,
                StitchedVideo.is_active == True
            ).update({"is_active": False})
            
            # Create new stitched video record
            stitched_video = StitchedVideo(
                capture_id=capture_id,
                project_id=project_id,
                s3_key=s3_key,
                s3_url=s3_manager.get_public_url(s3_key, "video/mp4"),
                file_name=filename,
                file_size=file_size,
                stitch_type=stitch_type,
                output_format="mp4",
                is_active=True
            )
            
            db.add(stitched_video)
            db.commit()
            db.refresh(stitched_video)
            
            logger.info(f"Stitched video uploaded and recorded: {stitched_video.id}")
            
            return {
                "success": True,
                "stitched_video_id": stitched_video.id,
                "s3_key": s3_key,
                "s3_url": stitched_video.s3_url,
                "file_size": file_size
            }
            
        except Exception as e:
            logger.error(f"Error uploading stitched video: {str(e)}")
            return {
                "success": False,
                "error": str(e)
            }
    
    async def compile_linux_sdk_example(self) -> bool:
        """Compile the Linux SDK example if not already compiled."""
        try:
            if self.current_os != "linux":
                return False
                
            example_dir = os.path.join(os.getcwd(), "linux-sdk", "MediaSDK-3.0.1", "example")
            compiled_exe = os.path.join(example_dir, "testSDKDemo")
            
            # Check if already compiled
            if os.path.exists(compiled_exe):
                logger.info("Linux SDK example already compiled")
                return True
            
            # Check if source files exist
            main_cc = os.path.join(example_dir, "main.cc")
            if not os.path.exists(main_cc):
                logger.warning("Linux SDK main.cc not found")
                return False
            
            logger.info("Compiling Linux SDK example...")
            
            # Run compilation command
            cmd = ["g++", "main.cc", "-std=c++11", "-lMediaSDK", "-o", "testSDKDemo"]
            
            process = await asyncio.get_event_loop().run_in_executor(
                self.executor,
                lambda: subprocess.run(cmd, cwd=example_dir, capture_output=True, text=True)
            )
            
            if process.returncode == 0:
                logger.info("✅ Linux SDK example compiled successfully")
                return True
            else:
                logger.error(f"❌ Linux SDK compilation failed: {process.stderr}")
                return False
                
        except Exception as e:
            logger.error(f"Error compiling Linux SDK example: {str(e)}")
            return False
    
    async def cleanup_temp_files(self, temp_dir: str):
        """Clean up temporary files after processing."""
        try:
            import shutil
            if os.path.exists(temp_dir):
                shutil.rmtree(temp_dir)
                logger.info(f"Cleaned up temp directory: {temp_dir}")
        except Exception as e:
            logger.warning(f"Could not clean up temp directory {temp_dir}: {str(e)}")

    async def get_linux_sdk_status(self) -> Dict:
        """Get comprehensive Linux SDK status and setup information."""
        status = {
            "os": self.current_os,
            "sdk_available": False,
            "executable_path": None,
            "model_files_available": False,
            "compilation_ready": False,
            "setup_guide": [],
            "errors": []
        }
        
        try:
            # Check if we're on Linux
            if self.current_os != "linux":
                status["errors"].append("Not running on Linux")
                return status
            
            # Check SDK executable
            if hasattr(self, 'sdk_executable') and self.sdk_executable:
                if os.path.exists(self.sdk_executable):
                    status["sdk_available"] = True
                    status["executable_path"] = self.sdk_executable
                else:
                    status["errors"].append(f"SDK executable not found: {self.sdk_executable}")
            else:
                status["errors"].append("No SDK executable configured")
            
            # Check model files
            model_path = os.path.join(os.getcwd(), "linux-sdk", "MediaSDK-3.0.1", "modelfile")
            if os.path.exists(model_path):
                required_models = ["ai_stitcher_v2.ins", "colorplus_model.ins", "deflicker_86ccba0d.ins"]
                available_models = []
                for model in required_models:
                    if os.path.exists(os.path.join(model_path, model)):
                        available_models.append(model)
                
                if len(available_models) >= 2:  # At least 2 models available
                    status["model_files_available"] = True
                else:
                    status["errors"].append(f"Missing model files. Available: {available_models}")
            else:
                status["errors"].append("Model files directory not found")
            
            # Check compilation readiness
            example_dir = os.path.join(os.getcwd(), "linux-sdk", "MediaSDK-3.0.1", "example")
            if os.path.exists(os.path.join(example_dir, "main.cc")):
                status["compilation_ready"] = True
            else:
                status["errors"].append("SDK source files not found")
            
            # Generate setup guide
            if not status["sdk_available"]:
                status["setup_guide"].extend([
                    "1. Install Linux SDK: sudo dpkg -i linux-sdk/MediaSDK-3.0.1/libMediaSDK-dev-3.0.1.2-20250418_153137-amd64.deb",
                    "2. Or compile from source: cd linux-sdk/MediaSDK-3.0.1/example && g++ main.cc -std=c++11 -lMediaSDK -o testSDKDemo",
                    "3. Make sure the compiled executable is executable: chmod +x testSDKDemo"
                ])
            
            if not status["model_files_available"]:
                status["setup_guide"].append("4. Verify model files are in linux-sdk/MediaSDK-3.0.1/modelfile/")
            
        except Exception as e:
            status["errors"].append(f"Status check error: {str(e)}")
        
        return status

# Global instance
insta360_processor = Insta360Processor()