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
import shutil
import psutil  # For disk space checking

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
    """🔧 FIXED: Helper class to monitor and update stitching progress in real-time."""
    
    def __init__(self):
        self.progress_patterns = [
            r'progress:\s*(\d+)%',
            r'(\d+)%\s*complete',
            r'Processing:\s*(\d+)/(\d+)',
            r'Frame\s*(\d+)\s*of\s*(\d+)',
            r'process\s*=\s*(\d+)%',
            r'stitch_progress:\s*(\d+)%',
        ]
    
    def extract_progress(self, output_line: str) -> Optional[int]:
        """Extract progress percentage from SDK output line."""
        output_lower = output_line.lower()
        
        for pattern in self.progress_patterns:
            match = re.search(pattern, output_lower, re.IGNORECASE)
            if match:
                if len(match.groups()) == 1:
                    return min(int(match.group(1)), 100)
                elif len(match.groups()) == 2:
                    current = int(match.group(1))
                    total = int(match.group(2))
                    if total > 0:
                        return min(int((current / total) * 100), 100)
        
        return None
    
    async def update_capture_progress(self, capture_id: int, progress: int, status: str = None):
        """🔧 FIXED: Update capture progress with proper database connection management."""
        db = None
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
                logger.info(f"📊 PROGRESS UPDATE: Capture {capture_id} = {progress}%")
        except Exception as e:
            logger.error(f"❌ PROGRESS UPDATE FAILED: Capture {capture_id} - {str(e)}")
        finally:
            # 🔧 FIXED: Always close database connection
            if db:
                db.close()

# Initialize progress monitor
progress_monitor = ProgressMonitor()

class Insta360Processor:
    """🔧 FIXED: Enhanced Insta360 video processing with all major issues resolved."""
    
    def __init__(self):
        self.sdk_bin_path = settings.get_sdk_bin_path()
        self.temp_dir = settings.get_temp_dir()
        self.executor = ThreadPoolExecutor(max_workers=1)  # 🔧 FIXED: Limit concurrent stitching
        self.current_os = platform.system().lower()
        
        # 🔧 NEW: Track active stitching jobs
        self.active_jobs = set()
        self.max_concurrent_jobs = 2  # Limit concurrent stitching operations
        
        # Verify SDK installation
        self._verify_sdk_installation()
    
    def _check_disk_space(self, required_gb: float) -> bool:
        """🔧 NEW: Check if there's enough disk space for stitching."""
        try:
            # Check temp directory disk space
            temp_path = self.temp_dir
            if not os.path.exists(temp_path):
                temp_path = "/"  # Fallback to root
            
            disk_usage = psutil.disk_usage(temp_path)
            available_gb = disk_usage.free / (1024**3)
            
            logger.info(f"💾 DISK SPACE: Available={available_gb:.1f}GB, Required={required_gb:.1f}GB")
            
            if available_gb < required_gb:
                logger.error(f"❌ INSUFFICIENT DISK SPACE: Need {required_gb:.1f}GB, have {available_gb:.1f}GB")
                return False
            
            return True
        except Exception as e:
            logger.warning(f"⚠️ Could not check disk space: {str(e)}")
            return True  # Assume OK if can't check
    
    def _normalize_path_for_os(self, path: str) -> str:
        """Convert paths to the appropriate format for the current OS."""
        if not path:
            return path
            
        if self.current_os == "windows":
            if path.startswith('/tmp/'):
                windows_temp = tempfile.gettempdir()
                path = path.replace('/tmp/', windows_temp + os.sep)
            path = path.replace('/', os.sep)
        elif self.current_os == "linux":
            if '\\' in path:
                path = path.replace('\\', '/')
            if 'AppData' in path or 'Temp' in path:
                filename = os.path.basename(path)
                path = f"/tmp/{filename}"
        
        return os.path.normpath(path)
    
    def _create_os_appropriate_temp_dir(self, base_name: str) -> str:
        """Create a temporary directory with OS-appropriate path."""
        if self.current_os == "windows":
            temp_base = tempfile.gettempdir()
        else:
            temp_base = "/tmp"
        
        temp_dir = os.path.join(temp_base, "insta360_processing", base_name)
        os.makedirs(temp_dir, exist_ok=True)
        
        logger.info(f"📁 TEMP DIR CREATED: {temp_dir}")
        return temp_dir
       
    def _verify_sdk_installation(self):
        """Verify that the Insta360 MediaSDK is properly installed."""
        try:
            if not os.path.exists(self.sdk_bin_path):
                logger.warning(f"⚠️ Insta360 SDK not found at: {self.sdk_bin_path}")
                self.sdk_executable = None
                return
            
            # Enhanced executable detection for both OS
            if self.current_os == "linux":
                possible_executables = [
                    "testSDKDemo", "stitcherSDKTest", "MediaSDKTest", "main"
                ]
                
                project_linux_sdk_path = os.path.join(os.getcwd(), "linux-sdk")
                if os.path.exists(project_linux_sdk_path):
                    example_dir = os.path.join(project_linux_sdk_path, "MediaSDK-3.0.1", "example")
                    if os.path.exists(example_dir):
                        compiled_exe = os.path.join(example_dir, "testSDKDemo")
                        if os.path.exists(compiled_exe):
                            possible_executables.insert(0, compiled_exe)
            else:
                possible_executables = [
                    "MediaSDKTest.exe", "main.exe", "MediaSDK.exe", "insta360_sdk.exe"
                ]
            
            sdk_executable = None
            for exe_name in possible_executables:
                if os.path.isabs(exe_name):
                    exe_path = exe_name
                else:
                    exe_path = os.path.join(self.sdk_bin_path, exe_name)
                    
                if os.path.exists(exe_path) and os.path.isfile(exe_path):
                    sdk_executable = exe_path
                    logger.info(f"✅ SDK FOUND: {sdk_executable}")
                    break
            
            if not sdk_executable:
                logger.warning("⚠️ No SDK executable found. Stitching disabled.")
                self.sdk_executable = None
                return
            
            self.sdk_executable = sdk_executable
            logger.info(f"✅ Insta360 SDK ready: {self.sdk_executable}")
            
        except Exception as e:
            logger.warning(f"⚠️ SDK verification failed: {str(e)}")
            self.sdk_executable = None
    
    async def download_videos_for_stitching(self, capture_id: int, project_id: int) -> Tuple[List[str], str]:
        """🔧 FIXED: Download .insv videos with parallel downloads and proper validation."""
        temp_dir = None
        try:
            # Create temp directory
            temp_dir_name = f"stitch_{capture_id}_{int(time.time())}"
            temp_dir = self._create_os_appropriate_temp_dir(temp_dir_name)
            
            # Get all .insv files for this capture with proper DB connection management
            db = None
            try:
                from database import get_db
                from tables import ProjectFile
                
                db = next(get_db())
                video_files = db.query(ProjectFile).filter(
                    ProjectFile.capture_id == capture_id,
                    ProjectFile.file_type.like('%video%'),
                    ProjectFile.file_name.like('%.insv')
                ).all()
            finally:
                if db:
                    db.close()
            
            if len(video_files) < 2:
                raise ValueError(f"Need at least 2 .insv files for stitching, found: {len(video_files)}")
            
            # Calculate total file size and check disk space
            total_size = sum(file.file_size for file in video_files)
            total_size_gb = total_size / (1024**3)
            required_space_gb = total_size_gb * 3  # Input + processing + output
            
            logger.info(f"📥 DOWNLOAD PLAN: {len(video_files)} files, {total_size_gb:.2f}GB total")
            
            if not self._check_disk_space(required_space_gb):
                raise RuntimeError(f"Insufficient disk space. Need {required_space_gb:.1f}GB")
            
            # 🔧 FIXED: Parallel downloads instead of sequential
            download_tasks = []
            local_paths = []
            
            for i, file in enumerate(video_files):
                local_filename = f"video_{i+1}.insv"
                local_path = os.path.join(temp_dir, local_filename)
                local_path = self._normalize_path_for_os(local_path)
                local_paths.append(local_path)
                
                # Create download task
                task = s3_manager.download_file_to_local(file.s3_key, local_path)
                download_tasks.append(task)
            
            # Execute all downloads in parallel
            logger.info(f"🚀 STARTING PARALLEL DOWNLOADS: {len(download_tasks)} files")
            download_start = time.time()
            
            download_results = await asyncio.gather(*download_tasks, return_exceptions=True)
            
            download_time = time.time() - download_start
            logger.info(f"📥 DOWNLOADS COMPLETE: {download_time:.2f}s")
            
            # Check download results
            failed_downloads = []
            for i, result in enumerate(download_results):
                if isinstance(result, Exception):
                    failed_downloads.append(f"File {i+1}: {str(result)}")
                elif not result:  # False return value
                    failed_downloads.append(f"File {i+1}: Download failed")
            
            if failed_downloads:
                raise RuntimeError(f"Downloads failed: {'; '.join(failed_downloads)}")
            
            # Verify all files exist and have content
            for i, local_path in enumerate(local_paths):
                if not os.path.exists(local_path):
                    raise RuntimeError(f"Downloaded file missing: {local_path}")
                
                file_size = os.path.getsize(local_path)
                if file_size == 0:
                    raise RuntimeError(f"Downloaded file is empty: {local_path}")
                
                logger.info(f"✅ VERIFIED: {os.path.basename(local_path)} ({file_size / (1024*1024):.2f}MB)")
            
            return local_paths, temp_dir
            
        except Exception as e:
            logger.error(f"❌ DOWNLOAD FAILED: {str(e)}")
            # 🔧 FIXED: Clean up on failure
            if temp_dir and os.path.exists(temp_dir):
                try:
                    shutil.rmtree(temp_dir)
                    logger.info(f"🧹 CLEANED UP: Failed download temp dir")
                except:
                    pass
            raise
    
    def _get_linux_sdk_configuration(self, base_config: Dict) -> Dict:
        """Get Linux SDK specific configuration with proper defaults."""
        config = base_config.copy() if base_config else {}
        
        linux_defaults = {
            'stitch_type': 'template',
            'output_width': 1920,
            'output_height': 960,
            'enable_cuda': False,
            'enable_stitchfusion': True,
            'enable_flowstate': False,
            'camera_accessory_type': 0
        }
        
        for key, default_value in linux_defaults.items():
            if key not in config:
                config[key] = default_value
        
        return config
    
    def _build_stitch_command(self, input_paths: List[str], output_path: str, configuration: Dict) -> List[str]:
        """Build the appropriate command for stitching based on OS and SDK."""
        config = configuration or {}
        output_width = config.get('output_width', 1920)
        output_height = config.get('output_height', 960)
        
        # Normalize all paths for the current OS
        normalized_input_paths = [self._normalize_path_for_os(path) for path in input_paths]
        normalized_output_path = self._normalize_path_for_os(output_path)
        
        if self.current_os == "linux":
            cmd_args = [
                self.sdk_executable,
                "-inputs"
            ] + normalized_input_paths + [
                "-output", normalized_output_path,
                "-stitch_type", config.get('stitch_type', 'template'),
                "-output_size", f"{output_width}x{output_height}",
                "-camera_accessory_type", "0"
            ]
            
            if config.get('disable_cuda', True):
                cmd_args.append("-disable_cuda")
            if config.get('enable_stitchfusion', True):
                cmd_args.append("-enable_stitchfusion")
                
        else:
            cmd_args = [
                self.sdk_executable,
                "-inputs"
            ] + normalized_input_paths + [
                "-output", normalized_output_path,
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
        """🔧 FIXED: Enhanced stitching with smart algorithm selection and better error handling."""
        try:
            if not hasattr(self, 'sdk_executable') or self.sdk_executable is None:
                return {"success": False, "error": "SDK not available", "processing_time_seconds": 0}
            
            # 🔧 FIXED: Check concurrent job limits
            if len(self.active_jobs) >= self.max_concurrent_jobs:
                return {"success": False, "error": "Too many concurrent stitching jobs", "processing_time_seconds": 0}
            
            # Add this job to active jobs
            job_id = f"stitch_{capture_id}_{int(time.time())}"
            self.active_jobs.add(job_id)
            
            try:
                # Setup Linux environment
                display_num = None
                if self.current_os == "linux":
                    success, display_num = LinuxHeadlessManager.setup_display()
                    if not success:
                        return {"success": False, "error": "Failed to setup headless display", "processing_time_seconds": 0}
                
                # Use appropriate configuration based on OS
                if self.current_os == "linux":
                    config = self._get_linux_sdk_configuration(configuration)
                else:
                    config = configuration or {}
                    config['stitch_type'] = 'template'
                
                # Validate input files
                processed_input_paths = []
                total_input_size = 0
                
                for path in input_paths:
                    normalized_path = self._normalize_path_for_os(path)
                    
                    if not os.path.exists(normalized_path):
                        return {"success": False, "error": f"Input file not found: {normalized_path}", "processing_time_seconds": 0}
                    
                    file_size = os.path.getsize(normalized_path)
                    total_input_size += file_size
                    logger.info(f"✅ INPUT VALIDATED: {normalized_path} ({file_size / (1024*1024):.2f}MB)")
                    processed_input_paths.append(normalized_path)
                
                # Smart algorithm selection based on file size
                total_size_gb = total_input_size / (1024**3)
                if total_size_gb < 1.0:
                    stitch_types_to_try = ["template"]  # Fast for small files
                elif total_size_gb < 3.0:
                    stitch_types_to_try = ["template", "optflow"]  # Medium files
                else:
                    stitch_types_to_try = ["template"]  # Large files - stick to fastest
                
                logger.info(f"🎯 SMART ALGORITHM SELECTION: {total_size_gb:.1f}GB → {stitch_types_to_try}")
                
                # Normalize output path
                normalized_output_path = self._normalize_path_for_os(output_path)
                output_dir = os.path.dirname(normalized_output_path)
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
                else:
                    working_directory = os.path.dirname(self.sdk_executable)
                    env = os.environ.copy()
                
                start_time = time.time()
                
                # Try algorithms with better progress tracking
                for attempt, stitch_type in enumerate(stitch_types_to_try, 1):
                    logger.info(f"🔄 ATTEMPT {attempt}/{len(stitch_types_to_try)}: {stitch_type}")
                
                    # Update progress - starting attempt
                    if capture_id:
                        base_progress = 20 + ((attempt - 1) * 30)  # 20%, 50%, 80%
                        await progress_monitor.update_capture_progress(capture_id, base_progress, "processing")
                    
                    # Update configuration
                    current_config = config.copy()
                    current_config['stitch_type'] = stitch_type
                    
                    # Build command
                    cmd_args = self._build_stitch_command(processed_input_paths, normalized_output_path, current_config)
                    logger.info(f"🚀 COMMAND: {' '.join(cmd_args[:5])}... (truncated)")
                    
                    try:
                        # Run command with timeout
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
                        last_progress = base_progress
                        
                        # Add timeout for long-running processes
                        timeout_seconds = 3600  # 1 hour max per attempt
                        start_monitor = time.time()
                        
                        while True:
                            # Check timeout
                            if time.time() - start_monitor > timeout_seconds:
                                logger.error(f"⏰ TIMEOUT: Attempt {attempt} exceeded {timeout_seconds}s")
                                process.terminate()
                                break
                            
                            output = process.stdout.readline()
                            error_output = process.stderr.readline()
                            
                            if output == '' and error_output == '' and process.poll() is not None:
                                break
                                
                            if output:
                                stdout_lines.append(output.strip())
                                
                                # Progress extraction and update
                                if capture_id:
                                    extracted_progress = progress_monitor.extract_progress(output)
                                    if extracted_progress is not None and extracted_progress > 0:
                                        # Scale progress within attempt range
                                        scaled_progress = base_progress + int(extracted_progress * 0.3)  # 30% range per attempt
                                        scaled_progress = min(scaled_progress, 95)  # Cap at 95%
                                        
                                        if scaled_progress > last_progress:
                                            await progress_monitor.update_capture_progress(capture_id, scaled_progress)
                                            last_progress = scaled_progress
                            
                            if error_output:
                                stderr_lines.append(error_output.strip())
                                if "error:" in error_output.lower() or "failed" in error_output.lower():
                                    logger.warning(f"⚠️ SDK WARNING: {error_output.strip()}")
                        
                        return_code = process.wait()
                        processing_time = time.time() - start_time
                        
                        logger.info(f"🏁 ATTEMPT {attempt} FINISHED: Return code {return_code}, Time {processing_time:.2f}s")
                        
                        # Check success
                        if return_code == 0 and os.path.exists(normalized_output_path) and os.path.getsize(normalized_output_path) > 0:
                            file_size = os.path.getsize(normalized_output_path)
                            logger.info(f"🎉 SUCCESS: {stitch_type} stitching complete! Output: {file_size / (1024*1024):.2f}MB")
                            
                            # Update to 100% progress
                            if capture_id:
                                await progress_monitor.update_capture_progress(capture_id, 100, "complete")
                            
                            return {
                                "success": True,
                                "output_path": normalized_output_path,
                                "file_size": file_size,
                                "processing_time_seconds": processing_time,
                                "configuration": current_config,
                                "stitch_type_used": stitch_type,
                                "attempt_number": attempt
                            }
                        else:
                            logger.warning(f"❌ ATTEMPT {attempt} FAILED: Return code {return_code}")
                            if os.path.exists(normalized_output_path):
                                logger.warning(f"   Output size: {os.path.getsize(normalized_output_path)} bytes")
                            
                            # Clean up failed output
                            try:
                                if os.path.exists(normalized_output_path):
                                    os.remove(normalized_output_path)
                            except:
                                pass
                            
                            continue  # Try next algorithm
                                
                    except Exception as e:
                        logger.error(f"❌ ATTEMPT {attempt} EXCEPTION: {str(e)}")
                        continue
                
                # All attempts failed
                if capture_id:
                    await progress_monitor.update_capture_progress(capture_id, 0, "failed")
                
                processing_time = time.time() - start_time
                return {
                    "success": False,
                    "error": f"All {len(stitch_types_to_try)} stitch attempts failed",
                    "processing_time_seconds": processing_time,
                    "attempts_made": len(stitch_types_to_try)
                }
                
            finally:
                # Remove job from active jobs
                self.active_jobs.discard(job_id)
                
        except Exception as e:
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
        """🔧 FIXED: Upload stitched video with streaming upload to prevent memory issues."""
        try:
            # Normalize the local path
            normalized_local_path = self._normalize_path_for_os(local_path)
            
            if not os.path.exists(normalized_local_path):
                raise RuntimeError(f"Stitched video file not found: {normalized_local_path}")
            
            file_size = os.path.getsize(normalized_local_path)
            file_size_mb = file_size / (1024 * 1024)
            
            # Generate S3 key
            timestamp = int(time.time())
            filename = f"stitched_video_{capture_id}_{timestamp}.mp4"
            s3_key = f"{settings.s3_prefix}{project_id}/captures/{capture_id}/stitched/{filename}"
            
            logger.info(f"📤 UPLOADING STITCHED VIDEO: {filename} ({file_size_mb:.2f}MB)")
            
            # 🔧 FIXED: Use streaming upload to prevent memory issues
            if file_size > 100 * 1024 * 1024:  # > 100MB
                # Create a fake UploadFile for large file streaming
                class FileWrapper:
                    def __init__(self, file_path):
                        self.file_path = file_path
                        self.file = None
                        self.filename = os.path.basename(file_path)
                        self.size = os.path.getsize(file_path)
                    
                    async def read(self, size=-1):
                        if self.file is None:
                            self.file = open(self.file_path, 'rb')
                        if size == -1:
                            return self.file.read()
                        return self.file.read(size)
                    
                    async def seek(self, offset, whence=0):
                        if self.file is None:
                            self.file = open(self.file_path, 'rb')
                        return self.file.seek(offset, whence)
                    
                    def close(self):
                        if self.file:
                            self.file.close()
                
                file_wrapper = FileWrapper(normalized_local_path)
                try:
                    # Use streaming multipart upload
                    upload_result = await s3_manager.upload_large_video_streaming_multipart(
                        file_wrapper, s3_key, "video/mp4", file_size
                    )
                finally:
                    file_wrapper.close()
                
                if not upload_result:
                    raise RuntimeError("Streaming upload failed")
                
                upload_success = True
                s3_url = upload_result["s3_url"]
                
            else:
                # Small files - use regular upload
                with open(normalized_local_path, 'rb') as f:
                    upload_success = await s3_manager.upload_file_object(
                        f.read(), s3_key, "video/mp4"
                    )
                s3_url = s3_manager.get_public_url(s3_key, "video/mp4")
            
            if not upload_success:
                raise RuntimeError("Failed to upload stitched video to S3")
            
            # 🔧 FIXED: Create database record with proper connection management
            db = None
            try:
                from database import get_db
                from tables import StitchedVideo
                
                db = next(get_db())
                
                # Deactivate previous stitched videos
                db.query(StitchedVideo).filter(
                    StitchedVideo.capture_id == capture_id,
                    StitchedVideo.is_active == True
                ).update({"is_active": False})
                
                # Create new record
                stitched_video = StitchedVideo(
                    capture_id=capture_id,
                    project_id=project_id,
                    s3_key=s3_key,
                    s3_url=s3_url,
                    file_name=filename,
                    file_size=file_size,
                    stitch_type=stitch_type,
                    output_format="mp4",
                    is_active=True
                )
                
                db.add(stitched_video)
                db.commit()
                db.refresh(stitched_video)
                
                logger.info(f"✅ UPLOAD COMPLETE: Stitched video {stitched_video.id}")
                
                return {
                    "success": True,
                    "stitched_video_id": stitched_video.id,
                    "s3_key": s3_key,
                    "s3_url": s3_url,
                    "file_size": file_size
                }
                
            finally:
                if db:
                    db.close()
                    
        except Exception as e:
            logger.error(f"❌ UPLOAD FAILED: {str(e)}")
            return {
                "success": False,
                "error": str(e)
            }
    
    async def cleanup_temp_files(self, temp_dir: str):
        """🔧 FIXED: Enhanced cleanup with better error handling."""
        try:
            normalized_temp_dir = self._normalize_path_for_os(temp_dir)
            
            if os.path.exists(normalized_temp_dir):
                # Get directory size before cleanup
                total_size = 0
                for dirpath, dirnames, filenames in os.walk(normalized_temp_dir):
                    for filename in filenames:
                        filepath = os.path.join(dirpath, filename)
                        try:
                            total_size += os.path.getsize(filepath)
                        except (OSError, IOError):
                            pass
                
                # Remove directory
                shutil.rmtree(normalized_temp_dir)
                
                size_mb = total_size / (1024 * 1024)
                logger.info(f"🧹 CLEANUP COMPLETE: Removed {normalized_temp_dir} ({size_mb:.2f}MB)")
            else:
                logger.info(f"🧹 CLEANUP SKIPPED: Directory doesn't exist: {normalized_temp_dir}")
                
        except Exception as e:
            logger.warning(f"⚠️ CLEANUP WARNING: Could not remove {temp_dir}: {str(e)}")
    
    def get_active_job_count(self) -> int:
        """🔧 NEW: Get number of active stitching jobs."""
        return len(self.active_jobs)
    
    def can_start_new_job(self) -> bool:
        """🔧 NEW: Check if a new stitching job can be started."""
        return len(self.active_jobs) < self.max_concurrent_jobs

# Global instance
insta360_processor = Insta360Processor()