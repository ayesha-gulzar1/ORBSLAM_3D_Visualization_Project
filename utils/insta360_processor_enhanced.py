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

class LinuxHeadlessManager:
    """Manage headless display for Linux SDK."""
    
    @staticmethod
    def setup_display() -> tuple[bool, str]:
        """Setup headless display and return success status and display number."""
        try:
            display_num = 99
            
            # Clean up any existing display
            subprocess.run(['pkill', '-f', f'Xvfb :{display_num}'], capture_output=True)
            lock_file = f"/tmp/.X{display_num}-lock"
            if os.path.exists(lock_file):
                os.remove(lock_file)
            
            # Start Xvfb
            cmd = [
                'Xvfb', f':{display_num}',
                '-screen', '0', '1920x1080x24',
                '-ac', '+extension', 'GLX', '+extension', 'RENDER',
                '-nolisten', 'tcp'
            ]
            
            subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            time.sleep(3)  # Wait for startup
            
            # Test if it's working
            env = os.environ.copy()
            env['DISPLAY'] = f':{display_num}'
            
            result = subprocess.run(['glxinfo'], env=env, capture_output=True, timeout=5)
            if result.returncode == 0 and b'OpenGL' in result.stdout:
                logger.info(f"✅ Headless display :{display_num} setup successfully")
                return True, str(display_num)
            else:
                logger.error("❌ Headless display test failed")
                return False, ""
                
        except Exception as e:
            logger.error(f"Error setting up headless display: {str(e)}")
            return False, ""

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
        
        # Enhanced progress patterns for Linux SDK output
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
    Enhanced Insta360 video processing with working headless Linux support.
    """
    
    def __init__(self):
        self.sdk_bin_path = settings.get_sdk_bin_path()
        self.temp_dir = settings.get_temp_dir()
        self.executor = ThreadPoolExecutor(max_workers=2)
        self.current_os = platform.system().lower()
        
        # Verify SDK installation
        self._verify_sdk_installation()
       
    def _verify_sdk_installation(self):
        """Verify that the Insta360 MediaSDK is properly installed."""
        try:
            # Check if the SDK binary directory exists
            if not os.path.exists(self.sdk_bin_path):
                logger.warning(f"Insta360 SDK not found at: {self.sdk_bin_path}")
                logger.warning("Stitching functionality will not be available")
                self.sdk_executable = None
                return
            
            # Enhanced executable detection for Linux
            if self.current_os == "linux":
                possible_executables = [
                    "testSDKDemo",                # Main Linux SDK executable
                    "stitcherSDKTest",            # Alternative name
                    "MediaSDKTest",               # Generic name
                    "main",                       # Standard Linux name
                ]
                
                # Check CameraSDK and MediaSDK directories
                project_linux_sdk_path = os.path.join(os.getcwd(), "linux-sdk")
                if os.path.exists(project_linux_sdk_path):
                    example_dir = os.path.join(project_linux_sdk_path, "MediaSDK-3.0.1", "example")
                    if os.path.exists(example_dir):
                        compiled_exe = os.path.join(example_dir, "testSDKDemo")
                        if os.path.exists(compiled_exe):
                            possible_executables.insert(0, compiled_exe)
            else:
                # Windows executables
                possible_executables = [
                    "MediaSDKTest.exe",
                    "main.exe",
                    "MediaSDK.exe",
                    "insta360_sdk.exe"
                ]
            
            sdk_executable = None
            for exe_name in possible_executables:
                if os.path.isabs(exe_name):
                    exe_path = exe_name
                else:
                    exe_path = os.path.join(self.sdk_bin_path, exe_name)
                    
                if os.path.exists(exe_path) and os.path.isfile(exe_path):
                    sdk_executable = exe_path
                    logger.info(f"Found SDK executable: {sdk_executable}")
                    break
            
            if not sdk_executable:
                logger.warning("No recognized executable found. Stitching functionality will not be available")
                self.sdk_executable = None
                return
            
            # Store the found executable
            self.sdk_executable = sdk_executable
            logger.info(f"✅ Insta360 SDK verification completed. Executable: {self.sdk_executable}")
            
        except Exception as e:
            logger.warning(f"SDK verification failed: {str(e)}")
            logger.warning("Stitching functionality will not be available")
            self.sdk_executable = None
    
    async def download_videos_for_stitching(self, capture_id: int, project_id: int) -> Tuple[List[str], str]:
        """Download .insv videos from S3 to local temp directory for stitching."""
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
            'stitch_type': 'template',
            'output_width': 1920,
            'output_height': 960,
            'enable_cuda': False,  # Disable CUDA for compatibility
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
        
        if self.current_os == "linux":
            # Linux command structure
            cmd_args = [
                self.sdk_executable,
                "-inputs"
            ] + input_paths + [
                "-output", output_path,
                "-stitch_type", config.get('stitch_type', 'template'),
                "-output_size", f"{output_width}x{output_height}",
                "-camera_accessory_type", "0"
            ]
            
            # Add Linux-specific options
            if config.get('disable_cuda', True):
                cmd_args.append("-disable_cuda")
            
            if config.get('enable_stitchfusion', True):
                cmd_args.append("-enable_stitchfusion")
            
            if config.get('enable_flowstate', False):
                cmd_args.append("-enable_flowstate")
            
            if config.get('bitrate'):
                cmd_args.extend(["-bitrate", str(config['bitrate'])])
                
        else:
            # Windows command structure
            cmd_args = [
                self.sdk_executable,
                "-inputs"
            ] + input_paths + [
                "-output", output_path,
                "-stitch_type", config.get('stitch_type', 'template'),
                "-output_size", f"{output_width}x{output_height}",
                "-camera_accessory_type", "0"
            ]
        
        return cmd_args

    async def stitch_videos(self, 
                        input_paths: List[str], 
                        output_path: str,
                        configuration: Dict = None,
                        capture_id: int = None) -> Dict:
        """Enhanced stitching with working headless Linux support."""
        try:
            if not hasattr(self, 'sdk_executable') or self.sdk_executable is None:
                return {"success": False, "error": "SDK not available", "processing_time_seconds": 0}
            
            # Setup Linux environment
            display_num = None
            if self.current_os == "linux":
                success, display_num = LinuxHeadlessManager.setup_display()
                if not success:
                    return {"success": False, "error": "Failed to setup headless display", "processing_time_seconds": 0}
            
            # Use Linux-specific configuration
            if self.current_os == "linux":
                config = self._get_linux_sdk_configuration(configuration)
            else:
                config = configuration or {}
            
            # Validate input files
            processed_input_paths = []
            for path in input_paths:
                if not os.path.exists(path):
                    return {"success": False, "error": f"Input file not found: {path}", "processing_time_seconds": 0}
                file_size = os.path.getsize(path)
                logger.info(f"✅ Found input file: {path} ({file_size / (1024*1024):.2f}MB)")
                processed_input_paths.append(path)
            
            # Ensure output directory exists
            output_dir = os.path.dirname(output_path)
            os.makedirs(output_dir, exist_ok=True)
            
            # Setup environment
            if self.current_os == "linux":
                working_directory = os.path.join(os.getcwd(), "linux-sdk", "MediaSDK-3.0.1", "example")
                env = os.environ.copy()
                env.update({
                    'DISPLAY': f':{display_num}',
                    'LD_LIBRARY_PATH': f"{os.path.join(os.getcwd(), 'linux-sdk', 'MediaSDK-3.0.1')}:{env.get('LD_LIBRARY_PATH', '')}",
                    'MESA_GL_VERSION_OVERRIDE': '3.3',
                    'MESA_GLSL_VERSION_OVERRIDE': '330',
                    'LIBGL_ALWAYS_SOFTWARE': '0',
                    'GALLIUM_DRIVER': 'llvmpipe',
                })
                logger.info(f"🔧 Linux Environment: DISPLAY=:{display_num}, Working Dir: {working_directory}")
            else:
                working_directory = os.path.dirname(self.sdk_executable)
                env = os.environ.copy()
            
            start_time = time.time()
            
            # Try all stitch types until one works
            stitch_types_to_try = ["template", "optflow", "dynamicstitch", "aistitch"]
            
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
                cmd_args = self._build_stitch_command(processed_input_paths, output_path, current_config)
                
                logger.info(f"Command: {' '.join(cmd_args)}")
                
                try:
                    # Run command with enhanced environment
                    process = await asyncio.get_event_loop().run_in_executor(
                        self.executor,
                        lambda: subprocess.Popen(
                            cmd_args, 
                            stdout=subprocess.PIPE, 
                            stderr=subprocess.PIPE, 
                            text=True, 
                            cwd=working_directory, 
                            env=env
                        )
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
                            
                            # Real-time progress extraction and database update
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
                            # Only log significant errors (skip GLFW warnings for headless mode)
                            if ("ErrorCode:" in error_output or "error:" in error_output.lower()) and "GLFW" not in error_output:
                                logger.warning(f"SDK Error: {error_output.strip()}")
                    
                    return_code = process.wait()
                    processing_time = time.time() - start_time
                    
                    logger.info(f"Attempt {attempt} completed with return code: {return_code}")
                    
                    # Check success - file exists and has content
                    if return_code == 0 and os.path.exists(output_path) and os.path.getsize(output_path) > 0:
                        file_size = os.path.getsize(output_path)
                        logger.info(f"✅ SUCCESS! Stitch type '{stitch_type}' worked! Output: {file_size / (1024*1024):.2f}MB")
                        
                        # Update to 100% progress on success
                        if capture_id:
                            await progress_monitor.update_capture_progress(capture_id, 100)
                        
                        return {
                            "success": True,
                            "output_path": output_path,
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
                        logger.warning(f"   Output exists: {os.path.exists(output_path)}")
                        if os.path.exists(output_path):
                            logger.warning(f"   Output size: {os.path.getsize(output_path)} bytes")
                        
                        continue
                        
                except Exception as e:
                    logger.error(f"Attempt {attempt} exception: {str(e)}")
                    continue
            
            # All attempts failed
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
                                   stitch_type: str = "template") -> Dict:
        """Upload stitched video to S3 and create database record."""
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
    
    async def cleanup_temp_files(self, temp_dir: str):
        """Clean up temporary files after processing."""
        try:
            import shutil
            if os.path.exists(temp_dir):
                shutil.rmtree(temp_dir)
                logger.info(f"Cleaned up temp directory: {temp_dir}")
        except Exception as e:
            logger.warning(f"Could not clean up temp directory {temp_dir}: {str(e)}")

# Global instance
insta360_processor = Insta360Processor()
