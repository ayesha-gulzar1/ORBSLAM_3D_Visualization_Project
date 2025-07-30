# utils/processors/base_insta360_processor.py - FIXED IMPORTS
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
from abc import ABC, abstractmethod
import sys
import hashlib

# Fix these imports - use absolute imports from project root
sys.path.append(os.path.dirname(os.path.dirname(os.path.dirname(__file__))))

from settings import settings
from utils.logger import logger
from utils.s3_helpers import s3_manager

# Export progress_monitor so it can be imported from this module
__all__ = ['BaseInsta360Processor', 'ProgressMonitor', 'progress_monitor']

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
        
        # Enhanced progress patterns for both Windows and Linux SDK output
        enhanced_progress_patterns = [
            r'process\s*=\s*(\d+)%',           # "process = 45%"
            r'progress:\s*(\d+)%',             # "progress: 45%"
            r'stitch_progress:\s*(\d+)%',      # "stitch_progress: 45%"
            r'(\d+)%\s*complete',              # "45% complete"
            r'Processing:\s*(\d+)/(\d+)',      # "Processing: 5/10"
            r'Frame\s*(\d+)\s*of\s*(\d+)',     # "Frame 150 of 300"
        ]
        
        # Combine base and enhanced patterns
        all_patterns = self.progress_patterns + enhanced_progress_patterns
        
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

# Initialize global progress monitor
progress_monitor = ProgressMonitor()

class BaseInsta360Processor(ABC):
    """
    Abstract base class for Insta360 video processing and stitching.
    Provides common functionality for both Windows and Linux processors.
    """
    
    def __init__(self):
        self.temp_dir = settings.get_temp_dir()
        self.executor = ThreadPoolExecutor(max_workers=2)  # Limit concurrent processing
        self.current_os = platform.system().lower()
        
        # Initialize OS-specific properties
        self._initialize_os_specific()
        
        # Verify SDK installation
        self._verify_sdk_installation()
    
    @abstractmethod
    def _initialize_os_specific(self):
        """Initialize OS-specific properties. Must be implemented by subclasses."""
        pass
    
    @abstractmethod
    def _verify_sdk_installation(self):
        """Verify SDK installation. Must be implemented by subclasses."""
        pass
    
    @abstractmethod
    def _build_stitch_command(self, input_paths: List[str], output_path: str, configuration: Dict) -> List[str]:
        """Build OS-specific stitch command. Must be implemented by subclasses."""
        pass
    
    @abstractmethod
    def _get_sdk_configuration(self, base_config: Dict) -> Dict:
        """Get OS-specific SDK configuration. Must be implemented by subclasses."""
        pass
    
    # Common methods that work across both OS
    
    async def download_videos_for_stitching(self, capture_id: int, project_id: int) -> Tuple[List[str], str]:
        """
        Download .insv videos from S3 to local temp directory for stitching.
        Enhanced with integrity verification.
        """
        try:
            # Create temp directory for this stitching job
            temp_dir = os.path.join(self.temp_dir, f"stitch_{capture_id}_{int(time.time())}")
            os.makedirs(temp_dir, exist_ok=True)
            logger.info(f"📁 Created temp directory: {temp_dir}")
            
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
            
            logger.info(f"📥 Downloading {len(video_files)} videos for stitching capture {capture_id}")
            
            # Download files to temp directory with enhanced error checking
            local_paths = []
            for i, file in enumerate(video_files):
                # Use original filename to preserve metadata
                original_name = file.file_name
                local_path = os.path.join(temp_dir, f"{i+1:02d}_{original_name}")
                
                logger.info(f"⬇️ Downloading {file.file_name} ({file.file_size / (1024*1024):.2f}MB)")
                
                # Download from S3 with retry logic
                max_retries = 3
                for attempt in range(max_retries):
                    try:
                        success = await s3_manager.download_file_to_local(file.s3_key, local_path)
                        if success:
                            # Verify download integrity
                            downloaded_size = os.path.getsize(local_path)
                            if downloaded_size != file.file_size:
                                logger.warning(f"⚠️ Size mismatch: expected {file.file_size}, got {downloaded_size}")
                                if attempt < max_retries - 1:
                                    logger.info(f"🔄 Retrying download (attempt {attempt + 2}/{max_retries})")
                                    os.remove(local_path)
                                    continue
                                else:
                                    raise ValueError(f"Download size mismatch after {max_retries} attempts")
                            
                            logger.info(f"✅ Successfully downloaded {original_name}")
                            break
                    except Exception as e:
                        if attempt < max_retries - 1:
                            logger.warning(f"⚠️ Download attempt {attempt + 1} failed: {str(e)}")
                            await asyncio.sleep(2 ** attempt)  # Exponential backoff
                        else:
                            raise
                
                local_paths.append(local_path)
            
            # Enhanced file validation before returning
            logger.info("🔍 Validating downloaded files...")
            validation_result = await self.validate_insv_files(local_paths)
            
            if not validation_result["valid"]:
                error_msg = f"File validation failed: {'; '.join(validation_result['errors'])}"
                logger.error(f"❌ {error_msg}")
                # Clean up invalid files
                await self.cleanup_temp_files(temp_dir)
                raise ValueError(error_msg)
            
            logger.info("✅ All files validated successfully")
            return local_paths, temp_dir
            
        except Exception as e:
            logger.error(f"❌ Error downloading videos for stitching: {str(e)}")
            raise
    
    async def validate_insv_files(self, file_paths: List[str]) -> Dict:
        """Enhanced validation for .insv files before stitching."""
        validation_results = []
        
        for path in file_paths:
            try:
                logger.info(f"🔍 VALIDATING FILE: {path}")
                
                # Check file exists and size
                if not os.path.exists(path):
                    validation_results.append(f"File not found: {path}")
                    continue
                    
                size = os.path.getsize(path)
                logger.info(f"📁 File size: {size / (1024*1024):.2f}MB")
                
                if size < 1024 * 1024:  # Less than 1MB
                    validation_results.append(f"File too small (likely corrupted): {path}")
                    continue
                
                # Enhanced file header validation
                with open(path, 'rb') as f:
                    # Read first 512 bytes for comprehensive header check
                    header = f.read(512)
                    
                    # Check for various Insta360 file signatures
                    valid_signatures = [
                        b'INSP',  # Standard Insta360 signature
                        b'8BPS',  # Alternative signature
                        b'\x00\x00\x00\x20ftypISOM',  # MP4-like container
                        b'ftyp',  # Generic MP4 container
                    ]
                    
                    is_valid_header = any(sig in header[:64] for sig in valid_signatures)
                    
                    if not is_valid_header:
                        # Log hex dump of first 32 bytes for debugging
                        hex_dump = ' '.join(f'{b:02x}' for b in header[:32])
                        logger.warning(f"🚨 INVALID HEADER for {path}: {hex_dump}")
                        validation_results.append(f"Invalid INSV header: {path}")
                        continue
                    
                    logger.info(f"✅ Valid header found for {path}")
                
                # Calculate file hash for integrity check
                import hashlib
                hash_md5 = hashlib.md5()
                with open(path, 'rb') as f:
                    # Read in chunks to avoid memory issues with large files
                    for chunk in iter(lambda: f.read(8192), b""):
                        hash_md5.update(chunk)
                
                file_hash = hash_md5.hexdigest()
                logger.info(f"🔐 File hash: {file_hash[:16]}...")
                
                # Try to read file with ffprobe if available (optional validation)
                try:
                    result = subprocess.run([
                        'ffprobe', '-v', 'quiet', '-print_format', 'json', 
                        '-show_format', '-show_streams', path
                    ], capture_output=True, text=True, timeout=30)
                    
                    if result.returncode == 0:
                        logger.info(f"✅ FFProbe validation passed for {path}")
                    else:
                        logger.warning(f"⚠️ FFProbe validation failed for {path}: {result.stderr}")
                        # Don't fail validation based on ffprobe alone
                        
                except (subprocess.TimeoutExpired, FileNotFoundError):
                    logger.info("FFProbe not available or timed out, skipping")
                    
            except Exception as e:
                validation_results.append(f"Validation error for {path}: {str(e)}")
                logger.error(f"❌ Validation error for {path}: {str(e)}")
        
        return {
            "valid": len(validation_results) == 0,
            "errors": validation_results
        }
    
    async def upload_stitched_video(self, 
                                   local_path: str, 
                                   capture_id: int, 
                                   project_id: int,
                                   stitch_type: str = "optflow") -> Dict:
        """
        Upload stitched video to S3 and create database record.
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
    
    async def cleanup_temp_files(self, temp_dir: str):
        """Clean up temporary files after processing."""
        try:
            import shutil
            if os.path.exists(temp_dir):
                shutil.rmtree(temp_dir)
                logger.info(f"Cleaned up temp directory: {temp_dir}")
        except Exception as e:
            logger.warning(f"Could not clean up temp directory {temp_dir}: {str(e)}")
    
    async def stitch_videos(self, 
                        input_paths: List[str], 
                        output_path: str,
                        configuration: Dict = None,
                        capture_id: int = None) -> Dict:
        """
        Common stitching logic that works for both Windows and Linux.
        Uses OS-specific methods for command building and configuration.
        """
        try:
            if not hasattr(self, 'sdk_executable') or self.sdk_executable is None:
                # Try OS-specific compilation if needed
                if await self._try_compile_sdk():
                    self._verify_sdk_installation()
                    if not hasattr(self, 'sdk_executable') or self.sdk_executable is None:
                        return {"success": False, "error": "SDK compilation succeeded but executable still not found", "processing_time_seconds": 0}
                else:
                    return {"success": False, "error": "SDK not available", "processing_time_seconds": 0}
            
            # Enhanced validation before processing
            logger.info("🔍 Pre-processing validation...")
            validation_result = await self.validate_insv_files(input_paths)
            if not validation_result["valid"]:
                return {
                    "success": False,
                    "error": f"File validation failed: {'; '.join(validation_result['errors'])}",
                    "processing_time_seconds": 0
                }
            
            # Get OS-specific configuration
            config = self._get_sdk_configuration(configuration)
            
            # Process input paths (OS-specific)
            processed_input_paths, processed_output_path = self._process_paths(input_paths, output_path)
            
            # Ensure output directory exists with proper permissions
            output_dir = os.path.dirname(processed_output_path)
            if not os.path.exists(output_dir):
                os.makedirs(output_dir, mode=0o755, exist_ok=True)
                logger.info(f"📁 Created output directory: {output_dir}")
            
            # Get OS-specific environment setup
            working_directory, env = self._setup_environment()
            
            start_time = time.time()
            
            # Try different stitch types
            stitch_types_to_try = self._get_stitch_types_to_try()
            
            for attempt, stitch_type in enumerate(stitch_types_to_try, 1):
                logger.info(f"🔄 ATTEMPT {attempt}: Trying stitch_type = '{stitch_type}'")
                
                if capture_id:
                    await progress_monitor.update_capture_progress(
                        capture_id, 
                        (attempt - 1) * 25,
                        "processing"
                    )
                
                current_config = config.copy()
                current_config['stitch_type'] = stitch_type
                
                cmd_args = self._build_stitch_command(processed_input_paths, processed_output_path, current_config)
                
                logger.info(f"🖥️ COMMAND: {' '.join(cmd_args)}")
                
                try:
                    # Enhanced process execution with timeout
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
                    
                    # Monitor with timeout (30 minutes max)
                    timeout_seconds = 30 * 60
                    start_process_time = time.time()
                    stdout_lines = []
                    stderr_lines = []
                    last_progress = 0
                    
                    while True:
                        # Check timeout
                        if time.time() - start_process_time > timeout_seconds:
                            logger.error(f"⏰ Process timed out after {timeout_seconds}s")
                            process.terminate()
                            break
                        
                        output = process.stdout.readline()
                        error_output = process.stderr.readline()
                        
                        if output == '' and error_output == '' and process.poll() is not None:
                            break
                            
                        if output:
                            stdout_lines.append(output.strip())
                            logger.info(f"SDK: {output.strip()}")
                            
                            if capture_id:
                                extracted_progress = progress_monitor.extract_progress(output)
                                if extracted_progress is not None and extracted_progress > last_progress:
                                    total_progress = ((attempt - 1) * 25) + (extracted_progress * 0.25)
                                    total_progress = min(int(total_progress), 95)
                                    await progress_monitor.update_capture_progress(capture_id, total_progress)
                                    last_progress = extracted_progress
                        
                        if error_output:
                            stderr_lines.append(error_output.strip())
                            logger.warning(f"SDK Error: {error_output.strip()}")
                    
                    return_code = process.wait()
                    processing_time = time.time() - start_time
                    
                    logger.info(f"📊 Attempt {attempt} completed: return_code={return_code}, time={processing_time:.2f}s")
                    
                    # Enhanced success validation
                    if return_code == 0 and os.path.exists(processed_output_path):
                        file_size = os.path.getsize(processed_output_path)
                        if file_size > 1024:  # At least 1KB
                            logger.info(f"🎉 SUCCESS! Stitch type '{stitch_type}' worked! Output: {file_size / (1024*1024):.2f}MB")
                            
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
                    
                    # Log detailed failure information
                    logger.warning(f"❌ ATTEMPT {attempt} FAILED:")
                    logger.warning(f"   Return code: {return_code}")
                    logger.warning(f"   Output exists: {os.path.exists(processed_output_path)}")
                    if os.path.exists(processed_output_path):
                        size = os.path.getsize(processed_output_path)
                        logger.warning(f"   Output size: {size} bytes")
                    
                    # Show critical errors
                    critical_errors = [line for line in stderr_lines if any(keyword in line.lower() for keyword in ['error', 'failed', 'invalid', 'corrupt'])]
                    if critical_errors:
                        logger.warning(f"   Critical errors: {'; '.join(critical_errors[-3:])}")
                    
                except Exception as e:
                    logger.error(f"❌ ATTEMPT {attempt} EXCEPTION: {str(e)}")
                    continue
            
            # All attempts failed
            if capture_id:
                await progress_monitor.update_capture_progress(capture_id, 0, "failed")
            
            processing_time = time.time() - start_time
            final_error = f"All {len(stitch_types_to_try)} stitch types failed. Check file format and SDK installation."
            
            return {
                "success": False,
                "error": final_error,
                "processing_time_seconds": processing_time,
                "attempts_made": len(stitch_types_to_try),
                "last_stderr": stderr_lines[-10:] if 'stderr_lines' in locals() else [],
                "last_stdout": stdout_lines[-10:] if 'stdout_lines' in locals() else []
            }
            
        except Exception as e:
            if capture_id:
                await progress_monitor.update_capture_progress(capture_id, 0, "failed")
            
            return {
                "success": False,
                "error": str(e),
                "processing_time_seconds": time.time() - start_time if 'start_time' in locals() else 0
            }
    
    # Abstract methods that must be implemented by OS-specific subclasses
    
    @abstractmethod
    async def _try_compile_sdk(self) -> bool:
        """Try to compile SDK if needed. OS-specific implementation."""
        pass
    
    @abstractmethod
    def _process_paths(self, input_paths: List[str], output_path: str) -> Tuple[List[str], str]:
        """Process and validate file paths. OS-specific implementation."""
        pass
    
    @abstractmethod
    def _setup_environment(self) -> Tuple[str, Dict]:
        """Setup working directory and environment variables. Returns (working_dir, env)."""
        pass
    
    @abstractmethod
    def _get_stitch_types_to_try(self) -> List[str]:
        """Get list of stitch types to try in order. OS-specific."""
        pass