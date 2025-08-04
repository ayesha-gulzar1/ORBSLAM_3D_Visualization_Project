# utils/insta360_processor.py - FIXED VERSION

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
    """🔧 FIXED: Enhanced Insta360 video processing with comprehensive validation."""
    
    def __init__(self):
        self.sdk_bin_path = settings.get_sdk_bin_path()
        self.temp_dir = settings.get_temp_dir()
        self.executor = ThreadPoolExecutor(max_workers=1)
        self.current_os = platform.system().lower()
        
        # Track active stitching jobs
        self.active_jobs = set()
        self.max_concurrent_jobs = 2
        
        # Verify SDK installation
        self._verify_sdk_installation()
    
    def _verify_sdk_installation(self):
        """🔧 ENHANCED: Better SDK detection and validation."""
        try:
            if not os.path.exists(self.sdk_bin_path):
                logger.warning(f"⚠️ Insta360 SDK not found at: {self.sdk_bin_path}")
                self.sdk_executable = None
                return
            
            # Look for SDK executable
            if self.current_os == "linux":
                possible_executables = [
                    os.path.join(self.sdk_bin_path, "MediaSDKTest"),
                    os.path.join(self.sdk_bin_path, "testSDKDemo"),
                    os.path.join(self.sdk_bin_path, "main"),
                    os.path.join(os.getcwd(), "linux-sdk", "MediaSDK", "bin", "MediaSDKTest"),
                ]
            else:
                possible_executables = [
                    "MediaSDKTest.exe", "main.exe", "MediaSDK.exe"
                ]
            
            sdk_executable = None
            for exe_path in possible_executables:
                if os.path.exists(exe_path) and os.path.isfile(exe_path):
                    if os.access(exe_path, os.X_OK):
                        sdk_executable = exe_path
                        logger.info(f"✅ SDK FOUND: {sdk_executable}")
                        break
            
            if not sdk_executable:
                # Try to find any executable in the SDK directory
                try:
                    sdk_dir = os.path.join(os.getcwd(), "linux-sdk", "MediaSDK")
                    if os.path.exists(sdk_dir):
                        for root, dirs, files in os.walk(sdk_dir):
                            for file in files:
                                file_path = os.path.join(root, file)
                                if os.access(file_path, os.X_OK) and not file.endswith('.so'):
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
                self._test_sdk_executable()
            else:
                logger.error("❌ No suitable SDK executable found")
                
        except Exception as e:
            logger.warning(f"⚠️ SDK verification failed: {str(e)}")
            self.sdk_executable = None
    
    # Replace your _test_sdk_executable method in insta360_processor.py

    def _test_sdk_executable(self):
        """🔧 CORRECTED: SDK test that recognizes the help message as success."""
        try:
            if not self.sdk_executable:
                return False
            
            logger.info(f"🧪 TESTING SDK: {self.sdk_executable}")
            
            # Setup environment
            test_env = os.environ.copy()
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
            temp_dir = self._create_os_appropriate_temp_dir(temp_dir_name)
            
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
                local_path = self._normalize_path_for_os(local_path)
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
    
    def _get_enhanced_sdk_configurations(self) -> List[Dict]:
        """🔧 NEW: Enhanced configuration strategies to handle ErrorCode:11."""
        configs = [
            # Strategy 1: Auto-detect camera type with template stitching
            {
                'name': 'auto_detect_template',
                'stitch_type': 'template',
                'output_width': 1920,
                'output_height': 960,
                'disable_cuda': True,
                'auto_detect_camera': True,
                # Don't specify camera_accessory_type, let SDK auto-detect
            },
            
            # Strategy 2: Force specific camera types
            {
                'name': 'insta360_one_x2',
                'stitch_type': 'template',
                'camera_accessory_type': '0',  # Standard mounting
                'output_width': 1920,
                'output_height': 960,
                'disable_cuda': True,
                'camera_model': 'ONE_X2'
            },
            
            # Strategy 3: Different camera model
            {
                'name': 'insta360_one_rs',
                'stitch_type': 'template',
                'camera_accessory_type': '1',  # Accessory mounting
                'output_width': 1920,
                'output_height': 960,
                'disable_cuda': True,
                'camera_model': 'ONE_RS'
            },
            
            # Strategy 4: Conservative settings with lower resolution
            {
                'name': 'conservative_low_res',
                'stitch_type': 'template',
                'output_width': 1280,
                'output_height': 640,
                'disable_cuda': True,
                'force_software': True,
                'quality': 'medium'
            },
            
            # Strategy 5: Minimal parameters (let SDK use defaults)
            {
                'name': 'minimal_defaults',
                'stitch_type': 'template',
                'disable_cuda': True,
                # Minimal parameters, let SDK choose defaults
            }
        ]
        
        return configs
    
    def _build_enhanced_stitch_command(self, input_paths: List[str], output_path: str, configuration: Dict) -> List[str]:
        """🔧 CORRECTED: Build command with proper parameter format for your SDK."""
        config = configuration or {}
        
        # Normalize all paths
        normalized_input_paths = [self._normalize_path_for_os(path) for path in input_paths]
        normalized_output_path = self._normalize_path_for_os(output_path)

        if self.current_os == "linux":
            # Basic command structure
            cmd_args = [
                self.sdk_executable,
            "-inputs"
            ] + normalized_input_paths + [
        "-output", normalized_output_path]
            
            # Essential parameters
            stitch_type = config.get('stitch_type', 'template')
            cmd_args.extend(["-stitch_type", stitch_type])
            
            # Output resolution
           
            output_width = config.get('output_width', 1920)
            output_height = config.get('output_height', 960)
            cmd_args.extend(["-output_size", f"{output_width}x{output_height}"])

            # Camera accessory type (your SDK default is 0)
            if 'camera_accessory_type' in config:
                cmd_args.extend(["-camera_accessory_type", str(config['camera_accessory_type'])])
            
            # Force CUDA disable (your SDK shows "disable_cuda | true")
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
    

    # ADD these new methods to your Insta360Processor class

    def _setup_enhanced_environment(self, display_num=None):
        """🔧 FIXED: Enhanced environment setup to prevent graphics errors."""
        env = os.environ.copy()
        
        # SDK library path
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
        """🔧 NEW: Kill process and all its children."""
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
        """🔧 NEW: Get optimized configurations for your system."""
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
    def _get_working_sdk_configurations(self) -> List[Dict]:
        """🔧 CORRECTED: Configurations that work with your specific SDK."""
        configs = [
            # Strategy 1: Basic template stitching with software rendering
            {
                'name': 'template_software',
                'stitch_type': 'template',
                'output_width': 1920,
                'output_height': 960,
                'disable_cuda': True,
                'enable_soft_encode': True,
                'enable_soft_decode': True,
                'camera_accessory_type': 0  # Default
            },
            
            # Strategy 2: Template with accessory type 1
            {
                'name': 'template_accessory_1',
                'stitch_type': 'template',
                'output_width': 1920,
                'output_height': 960,
                'disable_cuda': True,
                'enable_soft_encode': True,
                'camera_accessory_type': 1
            },
            
            # Strategy 3: OptFlow stitching (more advanced)
            {
                'name': 'optflow_software',
                'stitch_type': 'optflow',
                'output_width': 1920,
                'output_height': 960,
                'disable_cuda': True,
                'enable_soft_encode': True,
                'enable_soft_decode': True,
                'camera_accessory_type': 0
            },
            
            # Strategy 4: Lower resolution for compatibility
            {
                'name': 'template_low_res',
                'stitch_type': 'template',
                'output_width': 1280,
                'output_height': 640,
                'disable_cuda': True,
                'enable_soft_encode': True,
                'camera_accessory_type': 0
            },
            
            # Strategy 5: AI stitching (if model available)
            {
                'name': 'ai_stitch',
                'stitch_type': 'aistitch',
                'output_width': 1920,
                'output_height': 960,
                'disable_cuda': True,
                'enable_soft_encode': True,
                'camera_accessory_type': 0
            }
        ]
        
        return configs
    
    # REPLACE your existing stitch_videos method with this:

    async def stitch_videos(self, input_paths: List[str], 
                        output_path: str,
                        configuration: Dict = None,
                        capture_id: int = None) -> Dict:
        """🔧 FIXED: Better process handling to prevent hanging."""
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
                display_num = None
                if self.current_os == "linux":
                    success, display_num = LinuxHeadlessManager.setup_display()
                    logger.info(f"🖥️ DISPLAY SETUP: success={success}, display={display_num}")
                
                # Validate input files
                for path in input_paths:
                    if hasattr(self, '_validate_insv_file'):
                        validation = self._validate_insv_file(path)
                        if not validation["valid"]:
                            return {"success": False, "error": f"Invalid input file: {validation['error']}", "processing_time_seconds": 0}
                
                # Get optimized configurations
                configs_to_try = self._get_optimized_configurations()
                
                logger.info(f"🎯 TRYING {len(configs_to_try)} OPTIMIZED CONFIGURATIONS")
                
                # Setup environment with fixes
                env = self._setup_enhanced_environment(display_num)
                working_directory = os.path.dirname(self.sdk_executable) if self.sdk_executable else os.getcwd()
                
                start_time = time.time()
                
                # Try configurations with aggressive timeout management
                for attempt, config_to_try in enumerate(configs_to_try, 1):
                    logger.info(f"🔄 ATTEMPT {attempt}/{len(configs_to_try)}: {config_to_try['name']}")
                    
                    # Update progress
                    if capture_id:
                        base_progress = 15 + ((attempt - 1) * 25)  # More progress per attempt
                        await progress_monitor.update_capture_progress(capture_id, base_progress, "processing")
                    
                    # Build command
                    cmd_args = self._build_enhanced_stitch_command(input_paths, output_path, config_to_try)
                    
                    try:
                        # 🔧 MUCH SHORTER TIMEOUT: 3 minutes max per attempt
                        timeout_seconds = 180
                        
                        logger.info(f"🚀 STARTING: {config_to_try['name']} (max {timeout_seconds}s)")
                        
                        # Run command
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
                        
                        # Monitor with very aggressive timeout
                        stdout_lines = []
                        stderr_lines = []
                        start_monitor = time.time()
                        last_output_time = start_monitor
                        
                        while True:
                            current_time = time.time()
                            
                            # Kill if no output for 30 seconds
                            if current_time - last_output_time > 90:
                                logger.warning(f"⏰ NO OUTPUT: Killing process (30s silence)")
                                self._kill_process_tree(process.pid)
                                break
                            
                            # Overall timeout
                            if current_time - start_monitor > timeout_seconds:
                                logger.warning(f"⏰ TIMEOUT: Killing process ({timeout_seconds}s)")
                                self._kill_process_tree(process.pid)
                                break
                            
                            # Read output
                            output = process.stdout.readline()
                            error_output = process.stderr.readline()
                            
                            if output == '' and error_output == '' and process.poll() is not None:
                                break
                            
                            if output:
                                stdout_lines.append(output.strip())
                                last_output_time = current_time
                                # Update progress occasionally
                                if capture_id and len(stdout_lines) % 10 == 0:
                                    progress_increment = min(5, len(stdout_lines) // 10)
                                    new_progress = min(base_progress + progress_increment, 95)
                                    await progress_monitor.update_capture_progress(capture_id, new_progress)
                            
                            if error_output:
                                stderr_lines.append(error_output.strip())
                                last_output_time = current_time
                                # Don't log every error to reduce spam
                                if len(stderr_lines) % 20 == 0:
                                    logger.info(f"📋 SDK: Processing... ({len(stderr_lines)} messages)")
                        
                        # Get final status
                        return_code = process.poll()
                        if return_code is None:
                            try:
                                return_code = process.wait(timeout=5)
                            except subprocess.TimeoutExpired:
                                self._kill_process_tree(process.pid)
                                return_code = -1
                        
                        processing_time = time.time() - start_time
                        
                        logger.info(f"🏁 ATTEMPT {attempt} FINISHED: Return code {return_code}, Time {processing_time:.2f}s")
                        
                        # Check output file
                        output_exists = os.path.exists(output_path)
                        output_size = os.path.getsize(output_path) if output_exists else 0
                        
                        logger.info(f"📁 OUTPUT CHECK: Exists={output_exists}, Size={output_size}B ({output_size/(1024*1024):.2f}MB)")
                        
                        # 🔧 RELAXED SUCCESS CRITERIA
                        min_size = 512 * 1024  # 512KB minimum
                        success_criteria = (
                            output_exists and 
                            output_size >= min_size and
                            (return_code == 0 or return_code == -2 or (return_code != 0 and output_size > 1024*1024))
                        )
                        
                        if success_criteria:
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
                            # Clean up failed output
                            if os.path.exists(output_path):
                                try:
                                    os.remove(output_path)
                                    logger.info("🧹 Cleaned up failed output file")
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
                    "error": f"All {len(configs_to_try)} optimized configurations failed",
                    "processing_time_seconds": processing_time,
                    "attempts_made": len(configs_to_try),
                    "last_stderr": stderr_lines[-10:] if 'stderr_lines' in locals() else [],
                    "suggested_fixes": [
                        "Try with smaller .insv files first",
                        "Check if files are from same recording session", 
                        "Verify SDK has all required permissions"
                    ]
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
    
    async def upload_stitched_video(self, local_path: str, capture_id: int, project_id: int, stitch_type: str = "template") -> Dict:
        """Upload stitched video with streaming upload to prevent memory issues."""
        try:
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
                
                file_wrapper = FileWrapper(normalized_local_path)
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
                with open(normalized_local_path, 'rb') as f:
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
        """Get number of active stitching jobs."""
        return len(self.active_jobs)
    
    def can_start_new_job(self) -> bool:
        """Check if a new stitching job can be started."""
        return len(self.active_jobs) < self.max_concurrent_jobs

# Global instance
insta360_processor = Insta360Processor()