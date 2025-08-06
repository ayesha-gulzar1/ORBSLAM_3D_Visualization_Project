# utils/insta360_processor.py - LINUX ONLY VERSION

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
import psutil
import hashlib
import signal
import select 

from settings import settings
from utils.logger import logger
from utils.s3_helpers import s3_manager

class LinuxHeadlessManager:
    """Manage headless display for Linux SDK."""
    
    @staticmethod
    def setup_display() -> tuple[bool, str]:
        """Setup headless display with fallback options."""
        try:
            # Method 1: Try existing DISPLAY first
            if os.environ.get('DISPLAY'):
                logger.info(f"✅ Using existing DISPLAY: {os.environ['DISPLAY']}")
                return True, os.environ['DISPLAY'].replace(':', '')
            
            # Method 2: Try Xvfb
            if shutil.which('Xvfb'):
                return LinuxHeadlessManager._setup_xvfb()
            
            # Method 3: Skip headless entirely (fallback)
            logger.warning("⚠️ No display available - trying without headless setup")
            return True, "skip"
                
        except Exception as e:
            logger.error(f"Error setting up display: {str(e)}")
            return True, "skip"
    
    @staticmethod
    def _setup_xvfb() -> tuple[bool, str]:
        """Original Xvfb setup method."""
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
            time.sleep(3)
            
            # Test if it's working
            env = os.environ.copy()
            env['DISPLAY'] = f':{display_num}'
            
            result = subprocess.run(['glxinfo'], env=env, capture_output=True, timeout=5)
            if result.returncode == 0 and b'OpenGL' in result.stdout:
                logger.info(f"✅ Headless display :{display_num} setup successfully")
                return True, str(display_num)
            else:
                return False, ""
                
        except Exception as e:
            logger.error(f"Error setting up Xvfb: {str(e)}")
            return False, ""

class ProgressMonitor:
    """Helper class to monitor and update stitching progress in real-time."""
    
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
        """Update capture progress with proper database connection management."""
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
            if db:
                db.close()

# Initialize progress monitor
progress_monitor = ProgressMonitor()

class Insta360Processor:
    """🔧 LINUX ONLY: Enhanced Insta360 video processing with comprehensive validation."""
    
    def __init__(self):
        # Ensure we're on Linux
        if platform.system().lower() != "linux":
            raise RuntimeError("❌ This processor only supports Linux systems")
        
        self.sdk_bin_path = settings.get_sdk_bin_path()
        self.temp_dir = settings.get_temp_dir()
        self.executor = ThreadPoolExecutor(max_workers=2, thread_name_prefix="insta360")
        
        # Track active stitching jobs
        self.active_jobs = set()
        self.max_concurrent_jobs = 2
        
        # Verify SDK installation
        self._verify_sdk_installation()
    
    def _verify_sdk_installation(self):
        """🔧 UPDATED: SDK detection for both system and project installations."""
        try:
            if not os.path.exists(self.sdk_bin_path):
                logger.warning(f"⚠️ SDK bin path not found at: {self.sdk_bin_path}")
                self.sdk_executable = None
                return
            
            # 🔧 UPDATED: Look for executables in both system and project locations
            possible_executables = [
                # System installation paths
                "/usr/bin/MediaSDKTest",
                "/usr/local/bin/MediaSDKTest",
                "/usr/bin/stitcherSDKTest", 
                "/usr/local/bin/stitcherSDKTest",
                
                # Project installation paths (original logic)
                os.path.join(self.sdk_bin_path, "MediaSDKTest"),
                os.path.join(self.sdk_bin_path, "testSDKDemo"),
                os.path.join(self.sdk_bin_path, "main"),
                os.path.join(os.getcwd(), "linux-sdk", "MediaSDK", "bin", "MediaSDKTest"),
            ]
            
            sdk_executable = None
            for exe_path in possible_executables:
                if os.path.exists(exe_path) and os.path.isfile(exe_path):
                    if os.access(exe_path, os.X_OK):
                        sdk_executable = exe_path
                        logger.info(f"✅ SDK FOUND: {sdk_executable}")
                        break
            
            if not sdk_executable:
                # Try to find any executable in the SDK directory (fallback)
                try:
                    if os.path.isabs(self.sdk_bin_path):
                        # System path - check the directory directly
                        search_dir = self.sdk_bin_path
                    else:
                        # Project path - look in MediaSDK subdirectory
                        search_dir = os.path.join(os.getcwd(), "linux-sdk", "MediaSDK")
                    
                    if os.path.exists(search_dir):
                        for root, dirs, files in os.walk(search_dir):
                            for file in files:
                                file_path = os.path.join(root, file)
                                if os.access(file_path, os.X_OK) and not file.endswith('.so'):
                                    # Additional check: make sure it's likely the right executable
                                    if any(keyword in file.lower() for keyword in ['mediasdk', 'stitch', 'test']):
                                        sdk_executable = file_path
                                        logger.info(f"🔍 FOUND EXECUTABLE: {sdk_executable}")
                                        break
                            if sdk_executable:
                                break
                except Exception as e:
                    logger.error(f"Error scanning SDK directory: {e}")
            
            self.sdk_executable = sdk_executable
            if sdk_executable:
                logger.info(f"✅ Insta360 SDK ready: {self.sdk_executable}")
                # Test SDK with version command
               # self._test_sdk_executable()
            else:
                logger.error("❌ No suitable SDK executable found")
                
        except Exception as e:
            logger.warning(f"⚠️ SDK verification failed: {str(e)}")
            self.sdk_executable = None
    
    def _test_sdk_executable(self):
        """🔧 LINUX ONLY: SDK test that recognizes the help message as success."""
        try:
            if not self.sdk_executable:
                return False
            
            logger.info(f"🧪 TESTING SDK: {self.sdk_executable}")
            
            # Setup environment
            test_env = os.environ.copy()
            
            # 🔧 UPDATED: Use proper library path based on installation type
            if self.sdk_executable.startswith('/usr'):
                # System installation
                sdk_lib_path = "/usr/lib"
            else:
                # Project installation
                sdk_lib_path = os.path.join(os.getcwd(), "linux-sdk", "MediaSDK")
            
            test_env['LD_LIBRARY_PATH'] = f"{sdk_lib_path}:{test_env.get('LD_LIBRARY_PATH', '')}"
            
            working_dir = os.path.dirname(self.sdk_executable)
            
            try:
                # Test by running without arguments (should show help)
                result = subprocess.run(
                    [self.sdk_executable], 
                    capture_output=True, 
                    timeout=10, 
                    text=True,
                    cwd=working_dir,
                    env=test_env
                )
                
                # ✅ CORRECTED: Check for help message instead of return code
                output = result.stdout + result.stderr
                
                # Look for SDK-specific help indicators
                help_indicators = [
                    "can not find input_file",
                    "-inputs",
                    "-output", 
                    "-stitch_type",
                    "template",
                    "optflow"
                ]
                
                found_indicators = sum(1 for indicator in help_indicators if indicator in output)
                
                if found_indicators >= 3:  # If we find at least 3 indicators
                    logger.info("✅ SDK test passed - help message displayed correctly")
                    logger.info("🔧 Available stitch types: template, optflow, dynamicstitch, aistitch")
                    return True
                else:
                    logger.warning(f"⚠️ Unexpected SDK output: {output[:200]}...")
                    return False
                    
            except subprocess.TimeoutExpired:
                logger.warning("⏰ SDK test timed out")
                return False
            except Exception as test_error:
                logger.warning(f"⚠️ SDK test error: {str(test_error)}")
                return False
            
        except Exception as e:
            logger.error(f"❌ SDK test error: {str(e)}")
            return False
    
    def _validate_insv_file(self, file_path: str) -> Dict[str, any]:
        """🔧 NEW: Validate .insv file integrity and metadata."""
        validation_result = {
            "valid": False,
            "file_size": 0,
            "has_video_header": False,
            "checksum": None,
            "error": None
        }
        
        try:
            if not os.path.exists(file_path):
                validation_result["error"] = "File does not exist"
                return validation_result
            
            file_size = os.path.getsize(file_path)
            validation_result["file_size"] = file_size
            
            if file_size == 0:
                validation_result["error"] = "File is empty"
                return validation_result
            
            if file_size < 1024:  # Less than 1KB
                validation_result["error"] = "File too small to be valid video"
                return validation_result
            
            # Read first 1KB to check for video headers
            with open(file_path, 'rb') as f:
                header_data = f.read(1024)
                
                # Check for common video file signatures
                video_signatures = [
                    b'ftyp',  # MP4/MOV
                    b'RIFF',  # AVI
                    b'\x00\x00\x00\x18ftyp',  # MP4 variant
                    b'\x00\x00\x00\x1cftyp',  # MP4 variant
                ]
                
                for signature in video_signatures:
                    if signature in header_data:
                        validation_result["has_video_header"] = True
                        break
                
                # Generate checksum for first 1MB
                f.seek(0)
                chunk_size = min(1024*1024, file_size)  # 1MB or file size
                chunk_data = f.read(chunk_size)
                validation_result["checksum"] = hashlib.md5(chunk_data).hexdigest()
            
            validation_result["valid"] = True
            logger.info(f"✅ FILE VALIDATION: {os.path.basename(file_path)} - {file_size/(1024*1024):.2f}MB, Header: {validation_result['has_video_header']}")
            
        except Exception as e:
            validation_result["error"] = str(e)
            logger.error(f"❌ FILE VALIDATION ERROR: {file_path} - {str(e)}")
        
        return validation_result
    
    async def download_videos_for_stitching(self, capture_id: int, project_id: int) -> Tuple[List[str], str]:
        """🔧 ENHANCED: Download with comprehensive validation."""
        temp_dir = None
        try:
            # Create temp directory
            temp_dir_name = f"stitch_{capture_id}_{int(time.time())}"
            temp_dir = self._create_temp_dir(temp_dir_name)
            
            # Get all .insv files for this capture
            db = None
            try:
                from database import get_db
                from tables import ProjectFile
                
                db = next(get_db())
                video_files = db.query(ProjectFile).filter(
                    ProjectFile.capture_id == capture_id,
                    ProjectFile.file_type.like('%video%'),
                    ProjectFile.file_name.like('%.insv')
                ).order_by(ProjectFile.file_name).all()  # Order by name for consistent pairing
            finally:
                if db:
                    db.close()
            
            if len(video_files) < 2:
                raise ValueError(f"Need at least 2 .insv files for stitching, found: {len(video_files)}")
            
            logger.info(f"📥 DOWNLOAD PLAN: {len(video_files)} files")
            for i, file in enumerate(video_files):
                logger.info(f"  File {i+1}: {file.file_name} ({file.file_size/(1024*1024):.2f}MB)")
            
            # Check disk space
            total_size = sum(file.file_size for file in video_files)
            total_size_gb = total_size / (1024**3)
            required_space_gb = total_size_gb * 3
            
            if not self._check_disk_space(required_space_gb):
                raise RuntimeError(f"Insufficient disk space. Need {required_space_gb:.1f}GB")
            
            # Download files with validation
            local_paths = []
            download_tasks = []
            
            for i, file in enumerate(video_files):
                local_filename = f"video_{i+1}.insv"
                local_path = os.path.join(temp_dir, local_filename)
                local_paths.append(local_path)
                
                # Create download task
                task = s3_manager.download_file_to_local(file.s3_key, local_path)
                download_tasks.append(task)
            
            # Execute downloads in parallel
            download_start = time.time()
            download_results = await asyncio.gather(*download_tasks, return_exceptions=True)
            download_time = time.time() - download_start
            
            logger.info(f"📥 DOWNLOADS COMPLETE: {download_time:.2f}s")
            
            # Check download results
            failed_downloads = []
            for i, result in enumerate(download_results):
                if isinstance(result, Exception):
                    failed_downloads.append(f"File {i+1}: {str(result)}")
                elif not result:
                    failed_downloads.append(f"File {i+1}: Download failed")
            
            if failed_downloads:
                raise RuntimeError(f"Downloads failed: {'; '.join(failed_downloads)}")
            
            # 🔧 CRITICAL: Validate all downloaded files
            validation_failures = []
            for i, local_path in enumerate(local_paths):
                validation = self._validate_insv_file(local_path)
                if not validation["valid"]:
                    validation_failures.append(f"File {i+1} ({os.path.basename(local_path)}): {validation['error']}")
                else:
                    logger.info(f"✅ VALIDATED: {os.path.basename(local_path)} ({validation['file_size']/(1024*1024):.2f}MB)")
            
            if validation_failures:
                logger.error(f"❌ VALIDATION FAILURES: {validation_failures}")
                raise RuntimeError(f"File validation failed: {'; '.join(validation_failures)}")
            
            # 🔧 NEW: Check file pairing (ensure files are from same capture session)
            if len(local_paths) == 2:
                self._validate_file_pairing(local_paths[0], local_paths[1])
            
            return local_paths, temp_dir
            
        except Exception as e:
            logger.error(f"❌ DOWNLOAD FAILED: {str(e)}")
            if temp_dir and os.path.exists(temp_dir):
                try:
                    shutil.rmtree(temp_dir)
                except:
                    pass
            raise
    
    def _validate_file_pairing(self, file1_path: str, file2_path: str):
        """🔧 NEW: Validate that two .insv files are properly paired."""
        try:
            file1_size = os.path.getsize(file1_path)
            file2_size = os.path.getsize(file2_path)
            
            # Files should be relatively similar in size (within 50% difference)
            size_ratio = min(file1_size, file2_size) / max(file1_size, file2_size)
            if size_ratio < 0.5:
                logger.warning(f"⚠️ FILE SIZE MISMATCH: {file1_size/(1024*1024):.1f}MB vs {file2_size/(1024*1024):.1f}MB")
            else:
                logger.info(f"✅ FILE PAIRING OK: Similar sizes ({file1_size/(1024*1024):.1f}MB, {file2_size/(1024*1024):.1f}MB)")
            
        except Exception as e:
            logger.warning(f"⚠️ File pairing validation error: {str(e)}")
    
    def _build_stitch_command(self, input_paths: List[str], output_path: str, configuration: Dict) -> List[str]:
        """🔧 LINUX ONLY: Build command with proper parameter format for Linux SDK."""
        config = configuration or {}
        
        # Basic command structure
        cmd_args = [
            self.sdk_executable,
            "-inputs"
        ] + input_paths + [
            "-output", output_path
        ]
        
        # Essential parameters
        stitch_type = config.get('stitch_type', 'template')
        cmd_args.extend(["-stitch_type", stitch_type])
        
        # Output resolution
        output_width = config.get('output_width', 1920)
        output_height = config.get('output_height', 960)
        cmd_args.extend(["-output_size", f"{output_width}x{output_height}"])

        # Camera accessory type (SDK default is 0)
        if 'camera_accessory_type' in config:
            cmd_args.extend(["-camera_accessory_type", str(config['camera_accessory_type'])])
        
        # Force CUDA disable
        if config.get('disable_cuda', True):
            cmd_args.append("-disable_cuda")
        
        # Enable software encoding if needed
        if config.get('enable_soft_encode', True):
            cmd_args.append("-enable_soft_encode")
        
        # Enable software decoding if needed  
        if config.get('enable_soft_decode', True):
            cmd_args.append("-enable_soft_decode")
        
        # Bitrate (if specified)
        if 'bitrate' in config:
            cmd_args.extend(["-bitrate", str(config['bitrate'])])
        
        # Enable features based on config
        if config.get('enable_flowstate', False):
            cmd_args.append("-enable_flowstate")
        
        if config.get('enable_stitchfusion', False):
            cmd_args.append("-enable_stitchfusion")
        
        if config.get('enable_denoise', False):
            cmd_args.append("-enable_denoise")
        
        if config.get('enable_colorplus', False):
            cmd_args.append("-enable_colorplus")
        
        if config.get('enable_deflicker', False):
            cmd_args.append("-enable_deflicker")
        
        # H.265 encoder (if requested)
        if config.get('enable_h265_encoder', False):
            cmd_args.append("-enable_h265_encoder")
        
        logger.info(f"🔧 BUILT COMMAND: {cmd_args[0]} {' '.join(cmd_args[1:6])}... ({len(cmd_args)} total args)")
        
        return cmd_args

    def _setup_environment(self, display_num=None):
        """🔧 UPDATED: Enhanced environment setup for system-installed SDK."""
        env = os.environ.copy()
        
        # 🔧 UPDATED: SDK library path handling for system vs project installation
        if self.sdk_executable and self.sdk_executable.startswith('/usr'):
            # System installation - libraries are already in system paths
            sdk_lib_path = "/usr/lib"
            env['LD_LIBRARY_PATH'] = f"{sdk_lib_path}:{env.get('LD_LIBRARY_PATH', '')}"
        else:
            # Project installation - use original logic
            sdk_lib_path = os.path.join(os.getcwd(), "linux-sdk", "MediaSDK")
            env['LD_LIBRARY_PATH'] = f"{sdk_lib_path}:{env.get('LD_LIBRARY_PATH', '')}"
        
        # 🔧 CRITICAL: Force software rendering to avoid Vulkan/CUDA issues
        env.update({
            # Force software OpenGL
            'LIBGL_ALWAYS_SOFTWARE': '1',
            'GALLIUM_DRIVER': 'llvmpipe',
            'MESA_GL_VERSION_OVERRIDE': '3.3',
            'MESA_GLSL_VERSION_OVERRIDE': '330',
            
            # Disable hardware acceleration completely
            'VK_ICD_FILENAMES': '',  # Disable Vulkan
            'DISABLE_VK_LAYER_NV_optimus_1': '1',
            '__GL_SHADER_DISK_CACHE': '0',
            '__GL_THREADED_OPTIMIZATIONS': '0',
            
            # Force CPU-only processing
            'CUDA_VISIBLE_DEVICES': '',  # Hide CUDA devices
            'OPENCL_VENDOR_PATH': '',    # Disable OpenCL
            
            # Memory and threading
            'OMP_NUM_THREADS': '4',      # Limit OpenMP threads
            'MKL_NUM_THREADS': '4',      # Limit MKL threads
        })
        
        # Display setup
        if display_num and display_num != "skip":
            env['DISPLAY'] = f':{display_num}'
        elif os.environ.get('DISPLAY'):
            env['DISPLAY'] = os.environ['DISPLAY']
        else:
            env['DISPLAY'] = ':0'
        
        return env

    def _kill_process_tree(self, pid):
        """🔧 Kill process and all its children."""
        try:
            parent = psutil.Process(pid)
            children = parent.children(recursive=True)
            
            # Kill children first
            for child in children:
                try:
                    child.terminate()
                except:
                    pass
            
            # Kill parent
            try:
                parent.terminate()
            except:
                pass
            
            # Wait a moment, then force kill if needed
            time.sleep(2)
            
            for child in children:
                try:
                    if child.is_running():
                        child.kill()
                except:
                    pass
            
            try:
                if parent.is_running():
                    parent.kill()
            except:
                pass
                
        except Exception as e:
            logger.warning(f"⚠️ Process cleanup error: {str(e)}")

    def _get_optimized_configurations(self):
        """🔧 Get optimized configurations for Linux system."""
        return [
            {
                'name': 'fast_reliable',
                'stitch_type': 'template',
                'output_width': 1280,  # Lower resolution first
                'output_height': 640,
                'disable_cuda': True,
                'enable_soft_encode': True,
                'enable_soft_decode': True,
                'camera_accessory_type': 0
            },
            {
                'name': 'standard_quality',
                'stitch_type': 'template',
                'output_width': 1920,
                'output_height': 960,
                'disable_cuda': True,
                'enable_soft_encode': True,
                'enable_soft_decode': True,
                'camera_accessory_type': 0
            },
            {
                'name': 'alt_mounting',
                'stitch_type': 'template',
                'output_width': 1280,
                'output_height': 640,
                'disable_cuda': True,
                'enable_soft_encode': True,
                'enable_soft_decode': True,
                'camera_accessory_type': 1
            }
        ]

    async def stitch_videos(self, input_paths: List[str], 
                        output_path: str,
                        configuration: Dict = None,
                        capture_id: int = None) -> Dict:
        """🔧 FIXED: Non-blocking stitching that won't freeze your server."""
        try:
            if not hasattr(self, 'sdk_executable') or self.sdk_executable is None:
                return {"success": False, "error": "SDK not available", "processing_time_seconds": 0}
            
            # Check concurrent job limits
            if len(self.active_jobs) >= self.max_concurrent_jobs:
                return {"success": False, "error": "Too many concurrent stitching jobs", "processing_time_seconds": 0}
            
            job_id = f"stitch_{capture_id}_{int(time.time())}"
            self.active_jobs.add(job_id)
            
            try:
                # Setup Linux environment
                success, display_num = LinuxHeadlessManager.setup_display()
                logger.info(f"🖥️ DISPLAY SETUP: success={success}, display={display_num}")
                
                # Validate input files
                for path in input_paths:
                    validation = self._validate_insv_file(path)
                    if not validation["valid"]:
                        return {"success": False, "error": f"Invalid input file: {validation['error']}", "processing_time_seconds": 0}
                
                # Get optimized configurations
                configs_to_try = self._get_optimized_configurations()
                
                logger.info(f"🎯 TRYING {len(configs_to_try)} OPTIMIZED CONFIGURATIONS")
                
                # Setup environment
                env = self._setup_environment(display_num)
                working_directory = os.path.dirname(self.sdk_executable) if self.sdk_executable else os.getcwd()
                
                start_time = time.time()
                
                # Try configurations
                for attempt, config_to_try in enumerate(configs_to_try, 1):
                    logger.info(f"🔄 ATTEMPT {attempt}/{len(configs_to_try)}: {config_to_try['name']}")
                    
                    # Update progress
                    if capture_id:
                        base_progress = 15 + ((attempt - 1) * 25)
                        await progress_monitor.update_capture_progress(capture_id, base_progress, "processing")
                    
                    # Build command
                    cmd_args = self._build_stitch_command(input_paths, output_path, config_to_try)
                    
                    try:
                        logger.info(f"🚀 STARTING: {config_to_try['name']}")
                        
                        # Run process with lower priority
                        process = await asyncio.get_event_loop().run_in_executor(
                            self.executor,
                            lambda: subprocess.Popen(
                                cmd_args,
                                stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE,
                                text=True,
                                cwd=working_directory,
                                env=env,
                                preexec_fn=os.setpgrp  # Prevent CPU hogging
                            )
                        )
                        
                        # Set lower CPU priority
                        try:
                            p = psutil.Process(process.pid)
                            p.nice(10)  # Lower priority
                            logger.info(f"⚡ SET LOW PRIORITY: PID {process.pid}")
                        except Exception as e:
                            logger.warning(f"Could not set process priority: {e}")
                        
                        # NON-BLOCKING monitoring
                        stdout_lines = []
                        stderr_lines = []
                        start_monitor = time.time()
                        last_output_time = start_monitor
                        
                        # LONGER timeouts
                        total_input_size_gb = sum(os.path.getsize(path) for path in input_paths) / (1024 ** 3)
			timeout_seconds = min(18000, 600 + int(total_input_size_gb * 120))  # 10 min base + 2 min per GB, capped at 5 hours
			silence_timeout = 300  # Optional: update if needed                        
                        last_progress_value = 0
                        check_counter = 0
                        
                        logger.info(f"🕐 TIMEOUTS: Overall={timeout_seconds}s, Silence={silence_timeout}s")
                        
                        while True:
                            current_time = time.time()
                            
                            # 🔧 CRITICAL: Sleep 3 seconds instead of 0.1 to prevent blocking
                            await asyncio.sleep(3.0)
                            
                            # Check if process finished
                            return_code = process.poll()
                            if return_code is not None:
                                logger.info(f"📋 PROCESS FINISHED: Return code {return_code}")
                                break
                            
                            # Check output every 5 loops (15 seconds)
                            check_counter += 1
                            if check_counter % 5 == 0:
                                try:
                                    # Read available output without blocking
                                    import select
                                    if select.select([process.stdout], [], [], 0)[0]:
                                        output = process.stdout.readline()
                                        if output:
                                            stdout_lines.append(output.strip())
                                            last_output_time = current_time
                                            
                                            # Check progress
                                            current_progress = progress_monitor.extract_progress(output.strip())
                                            if current_progress is not None and current_progress != last_progress_value:
                                                last_progress_value = current_progress
                                                logger.info(f"🔄 PROGRESS: {current_progress}%")
                                                
                                                # Update database less frequently
                                                if capture_id and current_progress % 20 == 0:  # Every 20%
                                                    base_progress = 15 + ((attempt - 1) * 25)
                                                    new_progress = min(base_progress + (current_progress * 0.7), 95)
                                                    await progress_monitor.update_capture_progress(capture_id, int(new_progress))
                                    
                                    # Check stderr
                                    if select.select([process.stderr], [], [], 0)[0]:
                                        error_output = process.stderr.readline()
                                        if error_output:
                                            stderr_lines.append(error_output.strip())
                                            last_output_time = current_time
                                            
                                except Exception as read_error:
                                    logger.warning(f"Error reading output: {read_error}")
                            
                            # Timeout checks
                            total_elapsed = current_time - start_monitor
                            silence_elapsed = current_time - last_output_time
                            
                            if total_elapsed > timeout_seconds:
                                logger.warning(f"⏰ OVERALL TIMEOUT: {total_elapsed:.0f}s")
                                self._kill_process_tree(process.pid)
                                break
                            
                            if silence_elapsed > silence_timeout:
                                logger.warning(f"⏰ SILENCE TIMEOUT: {silence_elapsed:.0f}s")
                                self._kill_process_tree(process.pid)
                                break
                            
                            # 🔧 CRITICAL: Yield control to event loop every loop
                            await asyncio.sleep(0)
                        
                        # Get final status
                        return_code = process.poll()
                        if return_code is None:
                            try:
                                return_code = process.wait(timeout=10)
                            except subprocess.TimeoutExpired:
                                self._kill_process_tree(process.pid)
                                return_code = -1
                        
                        processing_time = time.time() - start_time
                        
                        logger.info(f"🏁 ATTEMPT {attempt} FINISHED: Return code {return_code}, Time {processing_time:.2f}s")
                        
                        # Check output file
                        output_exists = os.path.exists(output_path)
                        output_size = os.path.getsize(output_path) if output_exists else 0
                        
                        logger.info(f"📁 OUTPUT: Exists={output_exists}, Size={output_size/(1024*1024):.2f}MB")
                        
                        # Success criteria
                        min_size = 512 * 1024  # 512KB minimum
                        if output_exists and output_size >= min_size:
                            logger.info(f"🎉 SUCCESS: {config_to_try['name']} produced {output_size/(1024*1024):.2f}MB file!")
                            
                            if capture_id:
                                await progress_monitor.update_capture_progress(capture_id, 100, "complete")
                            
                            return {
                                "success": True,
                                "output_path": output_path,
                                "file_size": output_size,
                                "processing_time_seconds": processing_time,
                                "configuration": config_to_try,
                                "successful_strategy": config_to_try['name'],
                                "attempt_number": attempt,
                                "return_code": return_code
                            }
                        else:
                            logger.warning(f"❌ ATTEMPT {attempt} FAILED: Size too small or missing")
                            if os.path.exists(output_path):
                                try:
                                    os.remove(output_path)
                                except:
                                    pass
                            continue
                            
                    except Exception as e:
                        logger.error(f"❌ ATTEMPT {attempt} EXCEPTION: {str(e)}")
                        continue
                
                # All attempts failed
                if capture_id:
                    await progress_monitor.update_capture_progress(capture_id, 0, "failed")
                
                processing_time = time.time() - start_time
                return {
                    "success": False,
                    "error": f"All {len(configs_to_try)} configurations failed",
                    "processing_time_seconds": processing_time,
                    "attempts_made": len(configs_to_try),
                    "last_stderr": stderr_lines[-10:] if 'stderr_lines' in locals() else []
                }
                
            finally:
                self.active_jobs.discard(job_id)
                
        except Exception as e:
            if capture_id:
                await progress_monitor.update_capture_progress(capture_id, 0, "failed")
            
            return {
                "success": False,
                "error": str(e),
                "processing_time_seconds": time.time() - start_time if 'start_time' in locals() else 0
            }

    # Helper methods
    def _check_disk_space(self, required_gb: float) -> bool:
        """Check if there's enough disk space for stitching."""
        try:
            temp_path = self.temp_dir
            if not os.path.exists(temp_path):
                temp_path = "/"
            
            disk_usage = psutil.disk_usage(temp_path)
            available_gb = disk_usage.free / (1024**3)
            
            logger.info(f"💾 DISK SPACE: Available={available_gb:.1f}GB, Required={required_gb:.1f}GB")
            
            if available_gb < required_gb:
                logger.error(f"❌ INSUFFICIENT DISK SPACE: Need {required_gb:.1f}GB, have {available_gb:.1f}GB")
                return False
            
            return True
        except Exception as e:
            logger.warning(f"⚠️ Could not check disk space: {str(e)}")
            return True
    
    def _create_temp_dir(self, base_name: str) -> str:
        """Create a temporary directory for Linux."""
        temp_dir = os.path.join("/tmp", "insta360_processing", base_name)
        os.makedirs(temp_dir, exist_ok=True)
        
        logger.info(f"📁 TEMP DIR CREATED: {temp_dir}")
        return temp_dir
    
    async def upload_stitched_video(self, local_path: str, capture_id: int, project_id: int, stitch_type: str = "template") -> Dict:
        """Upload stitched video with streaming upload to prevent memory issues."""
        try:
            if not os.path.exists(local_path):
                raise RuntimeError(f"Stitched video file not found: {local_path}")
            
            file_size = os.path.getsize(local_path)
            file_size_mb = file_size / (1024 * 1024)
            
            # Generate S3 key
            timestamp = int(time.time())
            filename = f"stitched_video_{capture_id}_{timestamp}.mp4"
            s3_key = f"{settings.s3_prefix}{project_id}/captures/{capture_id}/stitched/{filename}"
            
            logger.info(f"📤 UPLOADING STITCHED VIDEO: {filename} ({file_size_mb:.2f}MB)")
            
            # Use streaming upload for large files
            if file_size > 100 * 1024 * 1024:  # > 100MB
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
                
                file_wrapper = FileWrapper(local_path)
                try:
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
                with open(local_path, 'rb') as f:
                    upload_success = await s3_manager.upload_file_object(
                        f.read(), s3_key, "video/mp4"
                    )
                s3_url = s3_manager.get_public_url(s3_key, "video/mp4")
            
            if not upload_success:
                raise RuntimeError("Failed to upload stitched video to S3")
            
            # Create database record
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
        """Enhanced cleanup with better error handling."""
        try:
            if os.path.exists(temp_dir):
                # Get directory size before cleanup
                total_size = 0
                for dirpath, dirnames, filenames in os.walk(temp_dir):
                    for filename in filenames:
                        filepath = os.path.join(dirpath, filename)
                        try:
                            total_size += os.path.getsize(filepath)
                        except (OSError, IOError):
                            pass
                
                # Remove directory
                shutil.rmtree(temp_dir)
                
                size_mb = total_size / (1024 * 1024)
                logger.info(f"🧹 CLEANUP COMPLETE: Removed {temp_dir} ({size_mb:.2f}MB)")
            else:
                logger.info(f"🧹 CLEANUP SKIPPED: Directory doesn't exist: {temp_dir}")
                
        except Exception as e:
            logger.warning(f"⚠️ CLEANUP WARNING: Could not remove {temp_dir}: {str(e)}")
    
    def get_active_job_count(self) -> int:
        """Get number of active stitching jobs."""
        return len(self.active_jobs)
    
    def can_start_new_job(self) -> bool:
        """Check if a new stitching job can be started."""
        return len(self.active_jobs) < self.max_concurrent_jobs

# Global instance
insta360_processor = Insta360Processor()
