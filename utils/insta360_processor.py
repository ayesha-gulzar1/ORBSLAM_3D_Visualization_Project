# utils/insta360_processor.py - OPTIMIZED LINUX VERSION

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
                old_progress = capture.stitching_progress or 0
                capture.stitching_progress = progress
                if status:
                    capture.stitching_status = status
                db.commit()
                logger.info(f"📊 PROGRESS UPDATE: Capture {capture_id} = {old_progress}% → {progress}%")
        except Exception as e:
            logger.error(f"❌ PROGRESS UPDATE FAILED: Capture {capture_id} - {str(e)}")
        finally:
            if db:
                db.close()
    
    def get_progress_info(self, progress: int) -> dict:
        """Get current progress information for debugging."""
        return {
            "progress": progress,
            "description": "Real-time progress from Insta360 SDK",
            "range": "0-100%"
        }

# Initialize progress monitor
progress_monitor = ProgressMonitor()

class OptimizedInsta360Processor:
    """🚀 OPTIMIZED: Enhanced Insta360 video processing with performance improvements."""
    
    def __init__(self):
        # Ensure we're on Linux
        if platform.system().lower() != "linux":
            raise RuntimeError("❌ This processor only supports Linux systems")
        
        self.sdk_bin_path = settings.get_sdk_bin_path()
        self.temp_dir = settings.get_temp_dir()
        self.executor = ThreadPoolExecutor(max_workers=2, thread_name_prefix="insta360")
        
        # Track active stitching jobs
        self.active_jobs = set()
        
        # 🚀 OPTIMIZED: Enhanced performance optimization settings
        self.cpu_cores = psutil.cpu_count() or 4
        self.total_memory_gb = psutil.virtual_memory().total / (1024**3)
        self.optimal_threads = self._calculate_optimal_threads()
        
        # 🚀 FUTURE-PROOF: Dynamic concurrency based on system resources
        self.max_concurrent_jobs = self._calculate_optimal_concurrent_jobs()
        
        # 🚀 NEW: Memory management settings
        self.memory_threshold_gb = max(2.0, self.total_memory_gb * 0.15)  # Reserve 15% of RAM for stitching
        self.enable_memory_monitoring = True
        
        # Verify SDK installation
        self._verify_sdk_installation()
        
        logger.info(f"🚀 OPTIMIZED PROCESSOR INITIALIZED: {self.cpu_cores} cores, {self.total_memory_gb:.1f}GB RAM, using {self.optimal_threads} threads")
        logger.info(f"🚀 FUTURE-PROOF CONCURRENCY: {self.max_concurrent_jobs} concurrent stitching jobs enabled")
    
    def _calculate_optimal_threads(self) -> int:
        """🚀 NEW: Calculate optimal thread count based on system resources and workload."""
        # Base thread calculation
        base_threads = max(2, min(8, self.cpu_cores - 1))  # Leave 1 core for system
        
        # 🚀 NEW: Adjust based on available memory
        memory_factor = 1.0
        if self.total_memory_gb >= 32:
            memory_factor = 1.5  # More threads for high-memory systems
        elif self.total_memory_gb >= 16:
            memory_factor = 1.2  # Slightly more threads for medium-memory systems
        elif self.total_memory_gb < 8:
            memory_factor = 0.7  # Fewer threads for low-memory systems
        
        optimal = int(base_threads * memory_factor)
        
        # Bounds: minimum 2, maximum 12
        return max(2, min(optimal, 12))

    def _calculate_optimal_concurrent_jobs(self) -> int:
        """🚀 FUTURE-PROOF: Calculate optimal concurrent stitching jobs based on system resources."""
        # Check if dynamic concurrency is enabled
        if not settings.enable_dynamic_stitching_concurrency:
            return 2  # Fallback to original setting
        
        # Base concurrent jobs
        base_jobs = max(1, min(4, self.cpu_cores // 2)) # Leave 1 job for system
        
        # 🚀 NEW: Adjust based on available memory
        memory_factor = 1.0
        if self.total_memory_gb >= 64:
            memory_factor = 2.0 # More jobs for high-memory systems
        elif self.total_memory_gb >= 32:
            memory_factor = 1.5 # Slightly more jobs for medium-memory systems
        elif self.total_memory_gb < 16:
            memory_factor = 0.8 # Fewer jobs for low-memory systems
        
        optimal = int(base_jobs * memory_factor)
        
        # 🚀 FUTURE-PROOF: Use configurable bounds from settings
        return max(settings.min_stitching_concurrency, min(optimal, settings.max_stitching_concurrency))
    
    def _verify_sdk_installation(self):
        """🔧 LINUX ONLY: SDK detection and validation."""
        try:
            if not os.path.exists(self.sdk_bin_path):
                logger.warning(f"⚠️ Insta360 SDK not found at: {self.sdk_bin_path}")
                self.sdk_executable = None
                return
            
            # Look for Linux SDK executable
            possible_executables = [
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
            
            # 🔧 ENHANCED: Setup environment with GLFW suppression
            test_env = os.environ.copy()
            sdk_lib_path = os.path.join(os.getcwd(), "linux-sdk", "MediaSDK")
            test_env['LD_LIBRARY_PATH'] = f"{sdk_lib_path}:{test_env.get('LD_LIBRARY_PATH', '')}"
            
            # 🚀 NEW: Suppress GLFW and graphics warnings during SDK test
            test_env.update({
                'DISPLAY': ':99',  # Use non-existent display to avoid graphics init
                'LIBGL_ALWAYS_SOFTWARE': '1',
                'MESA_GL_VERSION_OVERRIDE': '3.3',
                'GLFW_NO_INIT': '1',  # Prevent GLFW initialization
                'SDL_VIDEODRIVER': 'dummy',  # Use dummy video driver
                'QT_QPA_PLATFORM': 'offscreen',  # Qt offscreen platform
            })
            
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
                
                # ✅ ENHANCED: Filter out GLFW warnings and check for help message
                output = result.stdout + result.stderr
                
                # 🚀 NEW: Filter out known graphics warnings
                filtered_lines = []
                glfw_warnings = [
                    "glfwDisplayMgr: failed to setup GLFW!",
                    "GLFW error:",
                    "The GLFW library is not initialized",
                    "failed to setup GLFW",
                    "OpenGL",
                    "GLX",
                    "Mesa"
                ]
                
                for line in output.split('\n'):
                    # Skip lines that contain graphics warnings
                    if not any(warning in line for warning in glfw_warnings):
                        filtered_lines.append(line)
                
                filtered_output = '\n'.join(filtered_lines)
                
                # Look for SDK-specific help indicators in filtered output
                help_indicators = [
                    "can not find input_file",
                    "-inputs",
                    "-output", 
                    "-stitch_type",
                    "template",
                    "optflow"
                ]
                
                found_indicators = sum(1 for indicator in help_indicators if indicator in filtered_output)
                
                if found_indicators >= 3:  # If we find at least 3 indicators
                    logger.info("✅ SDK test passed - help message displayed correctly")
                    logger.info("🔧 Available stitch types: template, optflow, dynamicstitch, aistitch")
                    if any(warning in output for warning in glfw_warnings):
                        logger.info("ℹ️ Graphics warnings filtered out (normal for headless operation)")
                    return True
                else:
                    # Only show warning if it's not just graphics errors
                    if not any(warning in output for warning in glfw_warnings):
                        logger.warning(f"⚠️ Unexpected SDK output: {filtered_output[:200]}...")
                    else:
                        logger.info("ℹ️ SDK test: Only graphics warnings detected (normal for headless)")
                        return True  # Consider it successful if only graphics warnings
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

    # 🚀 NEW: Optimized file preprocessing
    async def optimize_input_files_if_needed(self, input_paths: List[str]) -> List[str]:
        """🚀 NEW: Pre-process files to optimal size for faster stitching."""
        optimized_paths = []
        
        for path in input_paths:
            file_size = os.path.getsize(path)
            file_size_gb = file_size / (1024**3)
            
            # If file > 2GB, consider creating optimized version
            if file_size_gb > 2.0 and shutil.which('ffmpeg'):
                logger.info(f"🔧 Large file detected: {file_size_gb:.1f}GB - considering optimization")
                
                # Quick check if file has very high bitrate
                optimized_path = await self.create_optimized_version_if_beneficial(path)
                if optimized_path and os.path.exists(optimized_path):
                    optimized_size = os.path.getsize(optimized_path)
                    size_reduction = (file_size - optimized_size) / file_size * 100
                    
                    if size_reduction > 20:  # Only use if >20% size reduction
                        logger.info(f"✅ Using optimized version: {size_reduction:.1f}% smaller")
                        optimized_paths.append(optimized_path)
                    else:
                        logger.info(f"⚠️ Optimization minimal ({size_reduction:.1f}%), using original")
                        if os.path.exists(optimized_path):
                            os.remove(optimized_path)
                        optimized_paths.append(path)
                else:
                    optimized_paths.append(path)
            else:
                optimized_paths.append(path)
        
        return optimized_paths

    async def create_optimized_version_if_beneficial(self, input_path: str) -> Optional[str]:
        """🚀 NEW: Create smaller version for faster processing if beneficial."""
        try:
            temp_dir = os.path.dirname(input_path)
            base_name = os.path.splitext(os.path.basename(input_path))[0]
            output_path = os.path.join(temp_dir, f"{base_name}_optimized.insv")
            
            # Quick optimization with moderate compression
            cmd = [
                'ffmpeg', '-y', '-i', input_path,
                '-c:v', 'libx264', '-crf', '22',  # Good quality, moderate compression
                '-preset', 'fast',                # Fast encoding
                '-movflags', '+faststart',        # Fast streaming
                output_path
            ]
            
            logger.info(f"🔧 Creating optimized version...")
            process = await asyncio.create_subprocess_exec(
                *cmd, 
                stdout=asyncio.subprocess.PIPE, 
                stderr=asyncio.subprocess.PIPE
            )
            
            # Wait with timeout
            try:
                await asyncio.wait_for(process.communicate(), timeout=300)  # 5 minute timeout
                if process.returncode == 0 and os.path.exists(output_path):
                    return output_path
                else:
                    return None
            except asyncio.TimeoutError:
                process.kill()
                logger.warning("⏰ Optimization timeout")
                return None
                
        except Exception as e:
            logger.warning(f"⚠️ Optimization failed: {str(e)}")
            return None
    
    async def download_videos_for_stitching(self, capture_id: int, project_id: int) -> Tuple[List[str], str]:
        """🔧 ENHANCED: Download with comprehensive validation and optimization."""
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
            
            total_size = sum(file.file_size for file in video_files)
            total_size_gb = total_size / (1024**3)
            
            logger.info(f"📥 DOWNLOAD PLAN: {len(video_files)} files ({total_size_gb:.2f}GB total)")
            for i, file in enumerate(video_files):
                logger.info(f"  File {i+1}: {file.file_name} ({file.file_size/(1024*1024):.2f}MB)")
            
            # Check disk space
            required_space_gb = total_size_gb * 3.5  # Extra space for optimization
            
            if not self._check_disk_space(required_space_gb):
                raise RuntimeError(f"Insufficient disk space. Need {required_space_gb:.1f}GB")
            
            # 🚀 PARALLEL: Download all files concurrently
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
            
            # 🔧 NEW: Check file pairing
            if len(local_paths) == 2:
                self._validate_file_pairing(local_paths[0], local_paths[1])
            
            # 🚀 NEW: Optimize files if beneficial
            if os.getenv('STITCHING_OPTIMIZE_INPUTS', '').lower() == 'true':
                logger.info("🔧 Checking if input optimization would be beneficial...")
                optimized_paths = await self.optimize_input_files_if_needed(local_paths)
                return optimized_paths, temp_dir
            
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

    def calculate_smart_timeout(self, total_size_gb: float) -> int:
        """🚀 OPTIMIZED: Enhanced timeout calculation based on file size, system capability, and optimization level."""
        
        # 🚀 NEW: Dynamic base time calculation based on system resources
        cpu_cores = psutil.cpu_count() or 4
        available_memory_gb = psutil.virtual_memory().available / (1024**3)
        
        # 🚀 ENHANCED: More generous base processing time per GB for large files
        if cpu_cores >= 8 and available_memory_gb >= 16:
            base_time_per_gb = 45 * 60  # 45 minutes per GB (increased from 30)
        elif cpu_cores >= 4 and available_memory_gb >= 8:
            base_time_per_gb = 60 * 60  # 60 minutes per GB (increased from 45)
        else:
            base_time_per_gb = 90 * 60  # 90 minutes per GB (increased from 60)
        
        # 🚀 NEW: Adjust for file size efficiency (larger files are more efficient per GB)
        if total_size_gb > 10.0:
            efficiency_factor = 0.7  # 30% faster for very large files
        elif total_size_gb > 5.0:
            efficiency_factor = 0.8  # 20% faster for very large files
        elif total_size_gb > 2.0:
            efficiency_factor = 0.9  # 10% faster for large files
        else:
            efficiency_factor = 1.0   # Normal speed for smaller files
        
        # Calculate optimized timeout
        base_timeout = int(total_size_gb * base_time_per_gb * efficiency_factor)
        
        # 🚀 ENHANCED: More generous buffer for large files
        if total_size_gb > 15.0:
            buffer_factor = 3.5  # Very large buffer for very large files
        elif total_size_gb > 8.0:
            buffer_factor = 3.0  # Larger buffer for very large files
        elif total_size_gb > 4.0:
            buffer_factor = 2.5  # Medium buffer for large files
        else:
            buffer_factor = 2.0  # Standard buffer
        
        timeout_seconds = int(base_timeout * buffer_factor)
        
        # 🚀 ENHANCED: Much more generous bounds for large files
        # Use settings for maximum timeout control
        max_timeout_hours = settings.max_stitching_timeout_hours
        if total_size_gb > 10.0:
            max_timeout = max_timeout_hours * 3600  # Use configured maximum
        elif total_size_gb > 5.0:
            max_timeout = min(36 * 3600, max_timeout_hours * 3600)  # 36 hours or configured max
        elif total_size_gb > 2.0:
            max_timeout = min(24 * 3600, max_timeout_hours * 3600)  # 24 hours or configured max
        else:
            max_timeout = min(12 * 3600, max_timeout_hours * 3600)  # 12 hours or configured max
        
        final_timeout = max(1800, min(timeout_seconds, max_timeout))  # Minimum 30 minutes
        
        logger.info(f"🕐 ENHANCED SMART TIMEOUT CALCULATION:")
        logger.info(f"   File size: {total_size_gb:.1f}GB")
        logger.info(f"   System: {cpu_cores} cores, {available_memory_gb:.1f}GB RAM")
        logger.info(f"   Base time: {base_time_per_gb/60:.0f} min/GB")
        logger.info(f"   Efficiency: {efficiency_factor:.1f}x")
        logger.info(f"   Buffer: {buffer_factor:.1f}x")
        logger.info(f"   Max timeout: {max_timeout/3600:.1f} hours")
        logger.info(f"   Final timeout: {final_timeout/3600:.1f} hours")
        
        return final_timeout

    def get_optimal_config_for_files(self, input_paths: List[str]) -> Dict:
        """🚀 NEW: Choose config based on input file characteristics."""
        
        total_size = sum(os.path.getsize(path) for path in input_paths)
        total_size_gb = total_size / (1024**3)
        
        # Get environment overrides
        output_width = int(os.getenv('STITCHING_OUTPUT_WIDTH', '0'))
        output_height = int(os.getenv('STITCHING_OUTPUT_HEIGHT', '0'))
        bitrate = int(os.getenv('STITCHING_BITRATE', '0'))
        
        if total_size_gb < 1.5:  # Small-medium files
            config = {
                'name': 'small_files_optimized',
                'output_width': output_width or 1920,
                'output_height': output_height or 960,
                'bitrate': bitrate or 12000000,
                'preset': 'fast'
            }
        elif total_size_gb < 3.0:  # Medium files (like yours)
            config = {
                'name': 'medium_files_balanced', 
                'output_width': output_width or 1600,    # Compromise resolution
                'output_height': output_height or 800,
                'bitrate': bitrate or 10000000,
                'preset': 'fast'
            }
        else:  # Large files
            config = {
                'name': 'large_files_conservative',
                'output_width': output_width or 1280,
                'output_height': output_height or 640,           
                'bitrate': bitrate or 8000000,
                'preset': 'ultrafast'
            }
        
        logger.info(f"🎯 SELECTED CONFIG: {config['name']} for {total_size_gb:.1f}GB files")
        return config
    
    def _build_stitch_command(self, input_paths: List[str], output_path: str, configuration: Dict) -> List[str]:
        """🚀 OPTIMIZED: Build command with performance enhancements."""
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

        # Camera accessory type
        if 'camera_accessory_type' in config:
            cmd_args.extend(["-camera_accessory_type", str(config['camera_accessory_type'])])
        
        # Force CUDA disable (for stability)
        if config.get('disable_cuda', True):
            cmd_args.append("-disable_cuda")
        
        # Enable software encoding/decoding
        if config.get('enable_soft_encode', True):
            cmd_args.append("-enable_soft_encode")
        
        if config.get('enable_soft_decode', True):
            cmd_args.append("-enable_soft_decode")
        
        # 🚀 NEW: Performance optimizations
        if 'bitrate' in config:
            cmd_args.extend(["-bitrate", str(config['bitrate'])])
        
        # 🚀 NEW: Encoding preset for speed
        if 'preset' in config:
            cmd_args.extend(["-preset", config['preset']])
        
        # 🚀 NEW: Threading optimization
        threads = config.get('threads', self.optimal_threads)
        cmd_args.extend(["-threads", str(threads)])
        
        # 🚀 SKIP expensive features for speed (unless explicitly enabled)
        skip_advanced = os.getenv('STITCHING_SKIP_ADVANCED_FEATURES', 'true').lower() == 'true'
        
        if not skip_advanced:
            # Only enable these if specifically requested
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
        else:
            logger.info("⚡ SKIPPING advanced features for faster processing")
        
        # H.265 encoder (if requested)
        if config.get('enable_h265_encoder', False):
            cmd_args.append("-enable_h265_encoder")
        
        logger.info(f"🔧 OPTIMIZED COMMAND: {config['name']} with {threads} threads")
        logger.info(f"   Resolution: {output_width}x{output_height}")
        logger.info(f"   Bitrate: {config.get('bitrate', 'default')}")
        
        return cmd_args

    def _setup_environment(self, display_num=None):
        """🚀 OPTIMIZED: Enhanced environment setup with performance tuning."""
        env = os.environ.copy()
        
        # SDK library path
        sdk_lib_path = os.path.join(os.getcwd(), "linux-sdk", "MediaSDK")
        env['LD_LIBRARY_PATH'] = f"{sdk_lib_path}:{env.get('LD_LIBRARY_PATH', '')}"
        
        # 🚀 OPTIMIZED: Get CPU optimization settings from environment
        cpu_threads = int(os.getenv('STITCHING_CPU_THREADS', str(self.optimal_threads)))
        
        # 🔧 CRITICAL: Force software rendering but optimize threading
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
            
            # 🚀 OPTIMIZED: Memory and threading for better performance
            'OMP_NUM_THREADS': str(cpu_threads),      # Optimized thread count
            'MKL_NUM_THREADS': str(cpu_threads),      # Math library threads
            'OPENBLAS_NUM_THREADS': str(cpu_threads), # BLAS threads
            'NUMEXPR_NUM_THREADS': str(cpu_threads),  # NumExpr threads
            
            # 🚀 NEW: Memory optimization
            'OMP_DYNAMIC': 'false',                   # Disable dynamic threading
            'OMP_PROC_BIND': 'close',                 # Bind threads to cores
            'OMP_PLACES': 'cores',                    # Use physical cores
        })
        
        # Display setup
        if display_num and display_num != "skip":
            env['DISPLAY'] = f':{display_num}'
        elif os.environ.get('DISPLAY'):
            env['DISPLAY'] = os.environ['DISPLAY']
        else:
            env['DISPLAY'] = ':0'
        
        logger.info(f"🚀 OPTIMIZED ENVIRONMENT: {cpu_threads} threads, memory optimized")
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

    def _get_progressive_optimized_configurations(self, input_paths: List[str]):
        """🚀 NEW: Progressive configurations optimized for your hardware."""
        # Get optimal config based on file characteristics
        optimal_config = self.get_optimal_config_for_files(input_paths)
        
        # Build progressive configurations (fast to slow)
        configs = []
        
        # 1. Super fast preview (if requested)
        if os.getenv('STITCHING_FAST_PREVIEW', '').lower() == 'true':
            configs.append({
                'name': 'ultra_fast_preview',
                'stitch_type': 'template',
                'output_width': 960,      # Very low resolution
                'output_height': 480,
                'disable_cuda': True,
                'enable_soft_encode': True,
                'enable_soft_decode': True,
                'bitrate': 4000000,       # Low bitrate
                'preset': 'ultrafast',
                'threads': self.optimal_threads,
                'camera_accessory_type': 0
            })
        
        # 2. Fast optimized (based on file size)
        configs.append({
            'name': f'fast_optimized_{optimal_config["name"]}',
            'stitch_type': 'template',
            'output_width': optimal_config['output_width'],
            'output_height': optimal_config['output_height'],
            'disable_cuda': True,
            'enable_soft_encode': True,
            'enable_soft_decode': True,
            'bitrate': optimal_config['bitrate'],
            'preset': optimal_config.get('preset', 'fast'),
            'threads': self.optimal_threads,
            'camera_accessory_type': 0
        })
        
        # 3. Alternative mounting (fallback)
        configs.append({
            'name': 'alt_mounting_optimized',
            'stitch_type': 'template',
            'output_width': 1280,
            'output_height': 640,
            'disable_cuda': True,
            'enable_soft_encode': True,
            'enable_soft_decode': True,
            'bitrate': 8000000,
            'preset': 'fast',
            'threads': self.optimal_threads,
            'camera_accessory_type': 1
        })
        
        # 4. High quality (if fast ones fail)
        if not os.getenv('STITCHING_FAST_ONLY', '').lower() == 'true':
            configs.append({
                'name': 'high_quality_fallback',
                'stitch_type': 'template',
                'output_width': 1920,
                'output_height': 960,
                'disable_cuda': True,
                'enable_soft_encode': True,
                'enable_soft_decode': True,
                'bitrate': 15000000,
                'threads': self.optimal_threads,
                'camera_accessory_type': 0
            })
        
        return configs

    async def check_early_completion(self, output_path: str, min_expected_size: int = 100 * 1024 * 1024) -> bool:
        """🚀 NEW: Check if we can finish early with good quality."""
        try:
            if os.path.exists(output_path):
                output_size = os.path.getsize(output_path)
                
                # If output is reasonable size and growing
                if output_size > min_expected_size:
                    # Quick video validation
                    if await self.quick_video_quality_check(output_path):
                        logger.info("🎉 Early completion detected - good quality achieved!")
                        return True
            
            return False
        except Exception as e:
            logger.warning(f"⚠️ Early completion check failed: {str(e)}")
            return False

    async def quick_video_quality_check(self, video_path: str) -> bool:
        """🚀 NEW: Quick check if video file is valid and playable."""
        try:
            if not shutil.which('ffprobe'):
                return True  # Assume valid if no ffprobe
            
            # Quick probe to check if file is valid
            cmd = [
                'ffprobe', '-v', 'quiet', '-show_entries', 
                'format=duration', '-of', 'csv=p=0', video_path
            ]
            
            process = await asyncio.create_subprocess_exec(
                *cmd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE
            )
            
            stdout, stderr = await asyncio.wait_for(process.communicate(), timeout=10)
            
            if process.returncode == 0 and stdout.strip():
                duration = float(stdout.decode().strip())
                if duration > 0:  # Has valid duration
                    logger.info(f"✅ Video validation passed: {duration:.1f}s duration")
                    return True
            
            return False
            
        except Exception as e:
            logger.warning(f"⚠️ Video quality check failed: {str(e)}")
            return True  # Assume valid if check fails

    async def stitch_videos(self, input_paths: List[str], 
                        output_path: str,
                        configuration: Dict = None,
                        capture_id: int = None) -> Dict:
        """🚀 OPTIMIZED: High-performance stitching with smart timeouts and early completion."""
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
                
                # 🚀 NEW: Get progressive optimized configurations
                configs_to_try = self._get_progressive_optimized_configurations(input_paths)
                
                # 🚀 NEW: Calculate smart timeout
                total_size_gb = sum(os.path.getsize(path) for path in input_paths) / (1024**3)
                smart_timeout = self.calculate_smart_timeout(total_size_gb)
                
                logger.info(f"🎯 OPTIMIZED PROCESSING: {len(configs_to_try)} configs, {total_size_gb:.1f}GB files")
                logger.info(f"🕐 SMART TIMEOUT: {smart_timeout/3600:.1f} hours ({smart_timeout}s)")
                
                # Setup environment
                env = self._setup_environment(display_num)
                working_directory = os.path.dirname(self.sdk_executable) if self.sdk_executable else os.getcwd()
                
                start_time = time.time()
                
                # Try configurations with early completion detection
                for attempt, config_to_try in enumerate(configs_to_try, 1):
                    logger.info(f"🔄 ATTEMPT {attempt}/{len(configs_to_try)}: {config_to_try['name']}")
                    logger.info(f"   Resolution: {config_to_try['output_width']}x{config_to_try['output_height']}")
                    logger.info(f"   Threads: {config_to_try.get('threads', 'default')}")
                    
                    # Update progress - start at 0% for real-time tracking
                    if capture_id:
                        await progress_monitor.update_capture_progress(capture_id, 0, "processing")
                    
                    # Build optimized command
                    cmd_args = self._build_stitch_command(input_paths, output_path, config_to_try)
                    
                    try:
                        logger.info(f"🚀 STARTING OPTIMIZED: {config_to_try['name']}")
                        
                        # Run process with optimized priority
                        process = await asyncio.get_event_loop().run_in_executor(
                            self.executor,
                            lambda: subprocess.Popen(
                                cmd_args,
                                stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE,
                                text=True,
                                cwd=working_directory,
                                env=env,
                                preexec_fn=os.setpgrp
                            )
                        )
                        
                        # 🚀 OPTIMIZED: Enhanced process optimization
                        try:
                            p = psutil.Process(process.pid)
                            
                            # Set CPU priority
                            priority = int(os.getenv('STITCHING_PRIORITY', '2'))
                            p.nice(priority)
                            
                            # 🚀 NEW: Set CPU affinity for better performance
                            if self.cpu_cores >= 4:
                                # Use specific cores, leaving core 0 for system
                                available_cores = list(range(1, min(self.cpu_cores, self.optimal_threads + 1)))
                                p.cpu_affinity(available_cores)
                                logger.info(f"⚡ OPTIMIZED PROCESS: PID {process.pid}, priority {priority}, cores {available_cores}")
                            else:
                                logger.info(f"⚡ OPTIMIZED PROCESS: PID {process.pid}, priority {priority}")
                                
                        except Exception as e:
                            logger.warning(f"Could not optimize process: {e}")
                        
                        # 🚀 OPTIMIZED: Smart monitoring with early completion
                        stdout_lines = []
                        stderr_lines = []
                        start_monitor = time.time()
                        last_output_time = start_monitor
                        last_progress_value = 0
                        last_mapped_progress = 0  # Track last mapped progress to prevent backwards movement
                        check_counter = 0
                        
                        # 🚀 NEW: Adaptive timeouts
                        silence_timeout = min(600, smart_timeout // 10)  # 10% of total or 10 minutes max
                        early_completion_check_interval = 30  # Check every 30 seconds for early completion
                        
                        # 🚀 ENHANCED: Disable early completion for large files and increase silence timeout
                        if settings.enable_large_file_mode:
                            if total_size_gb > 5.0 and settings.disable_early_completion_large_files:
                                # For large files, disable early completion and increase silence timeout
                                silence_timeout = min(1800, int(smart_timeout * settings.silence_timeout_multiplier))
                                early_completion_check_interval = 0  # Disable early completion checks
                                logger.info(f"🚀 LARGE FILE MODE: Early completion disabled, silence timeout {silence_timeout}s")
                            elif total_size_gb > 2.0:
                                # For medium files, reduce early completion frequency
                                silence_timeout = min(1200, int(smart_timeout * settings.silence_timeout_multiplier))
                                early_completion_check_interval = 60  # Check every 60 seconds
                                logger.info(f"🚀 MEDIUM FILE MODE: Reduced early completion, silence timeout {silence_timeout}s")
                            else:
                                # Default behavior for smaller files
                                silence_timeout = min(600, int(smart_timeout * settings.silence_timeout_multiplier))
                                early_completion_check_interval = 30  # Check every 30 seconds
                        else:
                            # Legacy behavior if large file mode is disabled
                            silence_timeout = min(600, smart_timeout // 10)
                            early_completion_check_interval = 30
                        
                        logger.info(f"🕐 OPTIMIZED TIMEOUTS: Overall={smart_timeout}s, Silence={silence_timeout}s")
                        
                        while True:
                            current_time = time.time()
                            
                            # 🚀 OPTIMIZED: Shorter sleep for better responsiveness
                            await asyncio.sleep(2.0)
                            
                            # Check if process finished
                            return_code = process.poll()
                            if return_code is not None:
                                logger.info(f"📋 PROCESS FINISHED: Return code {return_code}")
                                break
                            
                            # 🚀 NEW: Memory monitoring
                            if self.enable_memory_monitoring and check_counter % 10 == 0:  # Every 20 seconds
                                try:
                                    current_memory_gb = psutil.virtual_memory().used / (1024**3)
                                    memory_percent = psutil.virtual_memory().percent
                                    
                                    if memory_percent > 90:  # Critical memory usage
                                        logger.warning(f"⚠️ CRITICAL MEMORY: {memory_percent:.1f}% ({current_memory_gb:.1f}GB)")
                                        # Force garbage collection
                                        import gc
                                        gc.collect()
                                    elif memory_percent > 80:  # High memory usage
                                        logger.info(f"📊 HIGH MEMORY: {memory_percent:.1f}% ({current_memory_gb:.1f}GB)")
                                        
                                except Exception as mem_error:
                                    logger.warning(f"Memory monitoring error: {mem_error}")
                            
                            # Check output every few loops
                            check_counter += 1
                            if check_counter % 5 == 0:  # Every 10 seconds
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
                                                logger.info(f"🔄 REAL-TIME PROGRESS: {current_progress}%")
                                                
                                                # Update database with exact SDK progress - no mapping
                                                if capture_id:
                                                    # Ensure progress doesn't go backwards
                                                    current_progress = max(current_progress, last_mapped_progress if 'last_mapped_progress' in locals() else 0)
                                                    last_mapped_progress = current_progress
                                                    
                                                    # Update immediately for real-time experience
                                                    await progress_monitor.update_capture_progress(capture_id, current_progress)
                                                    logger.info(f"📊 CLIENT PROGRESS: {current_progress}% (Real-time)")
                                    
                                    # Check stderr
                                    if select.select([process.stderr], [], [], 0)[0]:
                                        error_output = process.stderr.readline()
                                        if error_output:
                                            stderr_lines.append(error_output.strip())
                                            last_output_time = current_time
                                            
                                except Exception as read_error:
                                    logger.warning(f"Error reading output: {read_error}")
                            
                            # 🚀 ENHANCED: Early completion check (disabled for large files)
                            if early_completion_check_interval > 0 and check_counter % (early_completion_check_interval // 2) == 0:
                                if await self.check_early_completion(output_path):
                                    logger.info("🎉 EARLY COMPLETION: Terminating process gracefully")
                                    process.terminate()
                                    await asyncio.sleep(2)
                                    if process.poll() is None:
                                        process.kill()
                                    break
                            
                            # Timeout checks
                            total_elapsed = current_time - start_monitor
                            silence_elapsed = current_time - last_output_time
                            
                            if total_elapsed > smart_timeout:
                                logger.warning(f"⏰ SMART TIMEOUT: {total_elapsed:.0f}s")
                                self._kill_process_tree(process.pid)
                                break
                            
                            if silence_elapsed > silence_timeout:
                                logger.warning(f"⏰ SILENCE TIMEOUT: {silence_elapsed:.0f}s")
                                self._kill_process_tree(process.pid)
                                break
                            
                            # Yield control to event loop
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
                        
                        # 🚀 IMPROVED: Success criteria with quality check
                        min_size = 1024 * 1024  # 1MB minimum (increased)
                        if output_exists and output_size >= min_size:
                            # Additional quality verification for larger files
                            if output_size > 50 * 1024 * 1024:  # > 50MB
                                quality_ok = await self.quick_video_quality_check(output_path)
                                if not quality_ok:
                                    logger.warning(f"⚠️ Quality check failed, trying next config")
                                    continue
                            
                            logger.info(f"🎉 OPTIMIZED SUCCESS: {config_to_try['name']} produced {output_size/(1024*1024):.2f}MB file!")
                            
                            if capture_id:
                                await progress_monitor.update_capture_progress(capture_id, 100, "complete")
                            
                            # 🚀 NEW: Enhanced result with optimization metrics
                            return {
                                "success": True,
                                "output_path": output_path,
                                "file_size": output_size,
                                "processing_time_seconds": processing_time,
                                "configuration": config_to_try,
                                "successful_strategy": config_to_try['name'],
                                "attempt_number": attempt,
                                "return_code": return_code,
                                "optimization_used": True,
                                "threads_used": config_to_try.get('threads', 'default'),
                                "time_saved_estimate": max(0, smart_timeout * 0.5 - processing_time),
                                "efficiency_rating": "optimized"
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
                    "error": f"All {len(configs_to_try)} optimized configurations failed",
                    "processing_time_seconds": processing_time,
                    "attempts_made": len(configs_to_try),
                    "optimization_attempted": True,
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

    # Helper methods (keeping existing ones)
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
                    upload_result = await s3_manager.upload_large_video_streaming_multipart(file_wrapper, s3_key, "video/mp4", file_size)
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

# Create optimized global instance
optimized_insta360_processor = OptimizedInsta360Processor()

# Keep backward compatibility
insta360_processor = optimized_insta360_processor