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

from settings import settings
from utils.logger import logger
from utils.s3_helpers import s3_manager

class Insta360Processor:
    """
    Handles Insta360 video processing and stitching using the MediaSDK.
    """
    
    def __init__(self):
        self.sdk_bin_path = settings.get_sdk_bin_path()
        self.temp_dir = settings.get_temp_dir()
        self.executor = ThreadPoolExecutor(max_workers=2)  # Limit concurrent processing
        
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
            
            # 🔧 FIX: Check for the actual executable file
            # MediaSDKTest.exe is for file processing, RealTimeStitcher is for live camera
            possible_executables = [
                "MediaSDKTest.exe",           # For processing pre-recorded files
                "main.exe",                   # Standard name
                "main",                       # Linux/Mac
                "MediaSDK.exe",               # Alternative Windows name
                "insta360_sdk.exe"
                # Note: RealTimeStitcherSDKTest.exe is for live camera, not file processing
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
                except:
                    logger.warning(f"No executable found and cannot list directory: {self.sdk_bin_path}")
                
                # 🔧 TEMPORARY: Don't raise error, just warn and disable stitching
                logger.warning("Stitching functionality will not be available until SDK executable is configured")
                self.sdk_executable = None
                return
            
            # Store the found executable
            self.sdk_executable = sdk_executable
            
            # Check for required model files
            model_files = [
                "ai_stitch_model.ins",
                "ai_stitcher_model_v2.ins", 
                "colorplus_model.ins",
                "deflicker_86ccba0d.ins",
                "defringe_hr_dynamic_7b56e80f.ins",
                "jpg_denoise_9d006262.ins"
            ]
            
            sdk_model_path = os.path.join(self.sdk_bin_path, "..", "modelfile")
            missing_models = []
            for model_file in model_files:
                model_path = os.path.join(sdk_model_path, model_file)
                if not os.path.exists(model_path):
                    missing_models.append(model_file)
                    logger.warning(f"Model file not found: {model_path}")
            
            if missing_models:
                logger.warning(f"Missing model files: {missing_models}. Some features may not work.")
            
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
    
    # Fix the path issue in your stitch_videos method

    async def stitch_videos(self, 
                        input_paths: List[str], 
                        output_path: str,
                        configuration: Dict = None) -> Dict:
        """Stitch Insta360 videos using the MediaSDK."""
        try:
            if not hasattr(self, 'sdk_executable') or self.sdk_executable is None:
                return {"success": False, "error": "SDK not available", "processing_time_seconds": 0}
            
            config = configuration or {}
            output_width = config.get('output_width', 1920)
            output_height = config.get('output_height', 960)
            
            # 🔧 FIX: Convert Unix paths to Windows paths and verify files exist
            windows_input_paths = []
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
                    windows_input_paths.append(windows_path)
            
            # Convert output path to Windows format
            windows_output_path = output_path.replace('/', '\\')
            
            # Ensure output directory exists
            output_dir = os.path.dirname(windows_output_path)
            if not os.path.exists(output_dir):
                os.makedirs(output_dir, exist_ok=True)
                logger.info(f"Created output directory: {output_dir}")
            
            # Try all stitch types until one works
            stitch_types_to_try = ["template", "optflow", "dynamicstitch", "aistitch"]
            
            working_directory = os.path.dirname(self.sdk_executable)
            env = os.environ.copy()
            env['PATH'] = working_directory + os.pathsep + env.get('PATH', '')
            
            start_time = time.time()
            
            for attempt, stitch_type in enumerate(stitch_types_to_try, 1):
                logger.info(f"🔄 Attempt {attempt}: Trying stitch_type = {stitch_type}")
                
                # Build command with Windows paths
                cmd_args = [
                    self.sdk_executable,
                    "-inputs"
                ] + windows_input_paths + [
                    "-output", windows_output_path,
                    "-stitch_type", stitch_type,
                    "-output_size", f"{output_width}x{output_height}",
                    "-camera_accessory_type", "0"
                ]
                
                logger.info(f"Command: {' '.join(cmd_args)}")
                
                try:
                    # Run command
                    process = await asyncio.get_event_loop().run_in_executor(
                        self.executor,
                        lambda: subprocess.Popen(cmd_args, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, cwd=working_directory, env=env)
                    )
                    
                    # Monitor output
                    stdout_lines = []
                    stderr_lines = []
                    
                    while True:
                        output = process.stdout.readline()
                        error_output = process.stderr.readline()
                        
                        if output == '' and error_output == '' and process.poll() is not None:
                            break
                            
                        if output:
                            stdout_lines.append(output.strip())
                            logger.info(f"SDK: {output.strip()}")
                            
                            # Look for progress
                            if "progress:" in output:
                                logger.info(f"Progress: {output.strip()}")
                        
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
                    if return_code == 0 and os.path.exists(windows_output_path) and os.path.getsize(windows_output_path) > 0:
                        file_size = os.path.getsize(windows_output_path)
                        logger.info(f"✅ SUCCESS! Stitch type '{stitch_type}' worked! Output: {file_size / (1024*1024):.2f}MB")
                        
                        return {
                            "success": True,
                            "output_path": windows_output_path,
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
                        logger.warning(f"   Output exists: {os.path.exists(windows_output_path)}")
                        if os.path.exists(windows_output_path):
                            logger.warning(f"   Output size: {os.path.getsize(windows_output_path)} bytes")
                        
                        # Show key errors
                        error_lines = [line for line in stderr_lines if "ErrorCode:" in line or "error:" in line.lower()]
                        if error_lines:
                            logger.warning(f"   Key errors: {'; '.join(error_lines[:2])}")
                        
                        continue
                        
                except Exception as e:
                    logger.error(f"Attempt {attempt} exception: {str(e)}")
                    continue
            
            # All attempts failed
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