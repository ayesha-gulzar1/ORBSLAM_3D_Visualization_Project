import asyncio
import os
import json
import re
import subprocess
import tempfile
import time
import requests
import shutil
import boto3
from botocore.exceptions import ClientError
import uuid
from datetime import datetime, timezone
from typing import Dict, Any, Optional
from utils.logger import logger
from settings import settings


class SLAMProgressMonitor:
    """Progress monitor for ORB-SLAM3 processing with real-time updates."""
    
    def __init__(self):
        self.progress_patterns = [
            # ORB-SLAM3 specific progress patterns
            r'Frame\s*(\d+)\s*/\s*(\d+)',                    # Frame 150/300
            r'Processing frame:\s*(\d+)\s*of\s*(\d+)',       # Processing frame: 150 of 300
            r'Processed\s*(\d+)\s*frames',                   # Processed 150 frames
            r'KeyFrame\s*(\d+)\s*created',                   # KeyFrame 25 created
            r'Map points:\s*(\d+)',                          # Map points: 1500
            r'Tracking.*?(\d+)%',                            # Tracking progress: 45%
            r'Bundle Adjustment.*?(\d+)%',                   # Bundle Adjustment: 67%
            r'Loop Closure.*?(\d+)%',                        # Loop Closure: 89%
        ]
        
        # Stage weights for overall progress calculation
        self.stage_weights = {
            'initialization': 10,     # 0-10%
            'tracking': 60,          # 10-70%  
            'mapping': 20,           # 70-90%
            'optimization': 10       # 90-100%
        }
        
        self.current_stage = 'initialization'
        self.stage_progress = 0
        self.total_frames = 0
        self.processed_frames = 0
        self.keyframes_created = 0
    
    def extract_progress_from_output(self, output_line: str) -> Optional[Dict[str, Any]]:
        """Extract progress information from ORB-SLAM3 output."""
        output_lower = output_line.lower().strip()
        
        # Detect stage changes
        if 'system ready' in output_lower or 'slam initialized' in output_lower:
            self.current_stage = 'tracking'
            return {'stage': 'tracking', 'message': 'SLAM system initialized, starting tracking'}
        
        elif 'bundle adjustment' in output_lower:
            self.current_stage = 'mapping'
            return {'stage': 'mapping', 'message': 'Bundle adjustment in progress'}
        
        elif 'loop closure' in output_lower or 'global ba' in output_lower:
            self.current_stage = 'optimization'
            return {'stage': 'optimization', 'message': 'Loop closure and optimization'}
        
        elif 'trajectory saved' in output_lower or 'saving trajectory' in output_lower:
            return {'stage': 'complete', 'progress': 100, 'message': 'Trajectory generation complete'}
        
        # Extract numeric progress
        for pattern in self.progress_patterns:
            match = re.search(pattern, output_lower, re.IGNORECASE)
            if match:
                if len(match.groups()) == 2:  # Frame X/Y format
                    current = int(match.group(1))
                    total = int(match.group(2))
                    if total > 0:
                        self.processed_frames = current
                        self.total_frames = total
                        frame_progress = (current / total) * 100
                        
                        # Map frame progress to current stage
                        overall_progress = self._calculate_overall_progress(frame_progress)
                        
                        return {
                            'stage': self.current_stage,
                            'progress': min(overall_progress, 99),  # Never report 100% until truly complete
                            'frames_processed': current,
                            'total_frames': total,
                            'message': f'Processing frame {current}/{total}'
                        }
                
                elif len(match.groups()) == 1:  # Single number format
                    value = int(match.group(1))
                    
                    if 'keyframe' in output_lower:
                        self.keyframes_created = value
                        keyframe_progress = min((value / 50) * 100, 95)  # Assume ~50 keyframes max
                        overall_progress = self._calculate_overall_progress(keyframe_progress)
                        
                        return {
                            'stage': self.current_stage,
                            'progress': min(overall_progress, 99),
                            'keyframes': value,
                            'message': f'{value} keyframes created'
                        }
        
        return None
    
    def _calculate_overall_progress(self, stage_progress: float) -> int:
        """Calculate overall progress based on current stage and stage progress."""
        stage_start_percent = {
            'initialization': 0,
            'tracking': 10,
            'mapping': 70,
            'optimization': 90
        }
        
        start_percent = stage_start_percent.get(self.current_stage, 0)
        stage_weight = self.stage_weights.get(self.current_stage, 10)
        
        # Calculate progress within current stage
        progress_in_stage = (stage_progress / 100) * stage_weight
        overall_progress = start_percent + progress_in_stage
        
        return min(int(overall_progress), 99)
    
    async def update_capture_progress(self, capture_id: int, progress_info: Dict[str, Any]):
        """Update capture progress in database."""
        db = None
        try:
            from database import get_db
            from tables import Capture
            
            db = next(get_db())
            capture = db.query(Capture).filter(Capture.id == capture_id).first()
            if capture:
                # Update ORB-SLAM specific fields
                if hasattr(capture, 'orbslam_progress'):
                    old_progress = capture.orbslam_progress or 0
                    capture.orbslam_progress = progress_info.get('progress', 0)
                else:
                    # Add progress field if it doesn't exist
                    old_progress = 0
                
                capture.orbslam_keyframes = progress_info.get('keyframes', capture.orbslam_keyframes or 0)
                
                # Update processing stage information
                if hasattr(capture, 'orbslam_stage'):
                    capture.orbslam_stage = progress_info.get('stage', 'processing')
                
                db.commit()
                logger.info(f"SLAM PROGRESS UPDATE: Capture {capture_id} = {old_progress}% → {progress_info.get('progress', 0)}% [{progress_info.get('stage', 'unknown')}]")
                
        except Exception as e:
            logger.error(f"SLAM PROGRESS UPDATE FAILED: Capture {capture_id} - {str(e)}")
        finally:
            if db:
                db.close()


# Initialize global SLAM progress monitor
slam_progress_monitor = SLAMProgressMonitor()


class ORBSLAMProcessor:
    """Enhanced ORB-SLAM3 processor with progress tracking."""
    
    def __init__(self):
        # Use settings to determine ORB-SLAM3 availability
        if settings.orbslam_available:
            # ORB-SLAM3 is available (Ubuntu server)
            self.orbslam_path = settings.orbslam_base_path
            self.vocabulary_path = settings.orbslam_vocabulary
            self.config_path = settings.orbslam_config
            self.mono_executable = settings.orbslam_executable
            self.convert_script = settings.orbslam_convert_script
            
            logger.info(f"ORB-SLAM3 Configuration ({settings.environment}):")
            logger.info(f"   Base path: {self.orbslam_path}")
            logger.info(f"   Vocabulary: {self.vocabulary_path}")
            logger.info(f"   Config: {self.config_path}")
            logger.info(f"   Executable: {self.mono_executable}")
            
            # Initialize S3 client
            self.s3_client = boto3.client(
                's3',
                aws_access_key_id=settings.aws_access_key_id,
                aws_secret_access_key=settings.aws_secret_access_key,
                region_name=settings.aws_region
            )
            
            # Validate paths only if ORB-SLAM3 is supposed to be available
            self._validate_paths()
        else:
            # ORB-SLAM3 not available (local development)
            logger.info(f"ORB-SLAM3 not available on {settings.environment}")
            logger.info(f"ORB-SLAM3 processing will be gracefully disabled")
            self.orbslam_path = None
            self.s3_client = None
        
    def _validate_paths(self):
        """Validate that all required paths exist (only when ORB-SLAM3 should be available)."""
        paths_to_check = {
            "ORB-SLAM3 base": self.orbslam_path,
            "Vocabulary": self.vocabulary_path,
            "Config": self.config_path,
            "Executable": self.mono_executable
        }
        
        all_valid = True
        for name, path in paths_to_check.items():
            if path and os.path.exists(path):
                logger.info(f"✅ {name} found: {path}")
            else:
                logger.error(f"❌ {name} NOT found: {path}")
                all_valid = False
        
        if not all_valid:
            logger.error(f"ORB-SLAM3 setup incomplete on {settings.environment}")
        
    async def process_video(self, front_lens_video: Dict, capture_id: int) -> Optional[Dict]:
        """Process front lens video with ORB-SLAM3 including progress tracking."""
        
        # Check if ORB-SLAM3 is available before processing
        if not settings.orbslam_available:
            logger.info(f"ORB-SLAM3 not available on {settings.environment}")
            logger.info(f"Skipping ORB-SLAM3 processing for capture {capture_id}")
            logger.info(f"Video: {front_lens_video.get('file_name', 'unknown')} - uploaded successfully but not processed")
            
            # Return a mock response indicating ORB-SLAM3 was skipped
            return {
                "status": "skipped",
                "reason": f"ORB-SLAM3 not available on {settings.environment}",
                "environment": settings.environment,
                "capture_id": capture_id,
                "video_info": {
                    "file_name": front_lens_video.get('file_name', 'unknown'),
                    "s3_url": front_lens_video.get('s3_url', ''),
                    "processed_at": datetime.now(timezone.utc).isoformat()
                }
            }
        
        # ORB-SLAM3 is available, proceed with processing
        logger.info(f"Starting ORB-SLAM3 processing for capture {capture_id}")
        logger.info(f"Video: {front_lens_video.get('file_name', 'unknown')}")
        logger.info(f"Environment: {settings.environment}")
        
        # Initialize progress tracking
        await slam_progress_monitor.update_capture_progress(capture_id, {
            'progress': 0,
            'stage': 'initialization',
            'message': 'Starting ORB-SLAM3 processing'
        })
        
        try:
            # Step 1: Download video from S3 to server
            logger.info(f"STEP 1: Downloading video from S3...")
            await slam_progress_monitor.update_capture_progress(capture_id, {
                'progress': 5,
                'stage': 'initialization',
                'message': 'Downloading video from S3'
            })
            
            video_path = await self._download_video_to_server(front_lens_video['s3_url'], capture_id)
            if not video_path:
                logger.error(f"STEP 1 FAILED: Could not download video")
                return None
            logger.info(f"STEP 1 SUCCESS: Video saved to {video_path}")
            
            # Step 2: Create sequence directory
            logger.info(f"STEP 2: Creating sequence directory...")
            await slam_progress_monitor.update_capture_progress(capture_id, {
                'progress': 10,
                'stage': 'initialization',
                'message': 'Creating sequence directory and extracting frames'
            })
            
            sequence_dir = await self._create_sequence_directory(video_path, capture_id)
            if not sequence_dir:
                logger.error(f"STEP 2 FAILED: Could not create sequence")
                return None
            logger.info(f"STEP 2 SUCCESS: Sequence ready at {sequence_dir}")
            
            # Step 3: Run ORB-SLAM3 with progress monitoring and retry logic
            logger.info(f"STEP 3: Running ORB-SLAM3 with progress tracking and retry logic...")
            await slam_progress_monitor.update_capture_progress(capture_id, {
                'progress': 15,
                'stage': 'tracking',
                'message': 'Starting ORB-SLAM3 processing'
            })
            
            # Retry logic for ORB-SLAM3 processing
            max_retries = settings.orbslam_max_retries
            retry_count = 0
            success = False
            
            while retry_count <= max_retries and not success:
                if retry_count > 0:
                    logger.warning(f"ORB-SLAM3 retry attempt {retry_count}/{max_retries}")
                    await slam_progress_monitor.update_capture_progress(capture_id, {
                        'progress': 15,
                        'stage': 'tracking',
                        'message': f'Retrying ORB-SLAM3 processing (attempt {retry_count + 1})'
                    })
                    
                    # Clean up any partial results from previous attempt
                    await self._cleanup_partial_results(capture_id)
                    
                    # Verify sequence directory still exists before retry
                    if not os.path.exists(sequence_dir):
                        logger.error(f"Sequence directory missing after cleanup: {sequence_dir}")
                        logger.error(f"Cannot retry ORB-SLAM3 without sequence directory")
                        return None
                    
                    # Verify timestamps file exists
                    timestamps_file = f"{sequence_dir}/mav0/cam0/times.txt"
                    if not os.path.exists(timestamps_file):
                        logger.error(f"Timestamps file missing after cleanup: {timestamps_file}")
                        logger.error(f"Cannot retry ORB-SLAM3 without timestamps file")
                        return None
                
                success = await self._run_orbslam_with_progress(sequence_dir, capture_id)
                
                if not success:
                    retry_count += 1
                    if retry_count <= max_retries:
                        logger.warning(f"ORB-SLAM3 attempt {retry_count} failed, will retry...")
                        await asyncio.sleep(30)  # Wait 30 seconds before retry
                    else:
                        logger.error(f"STEP 3 FAILED: ORB-SLAM3 processing failed after {max_retries + 1} attempts")
                        return None
            
            logger.info(f"STEP 3 SUCCESS: ORB-SLAM3 completed after {retry_count + 1} attempts")
            
            # Step 4: Extract trajectory data
            logger.info(f"STEP 4: Extracting trajectory data...")
            await slam_progress_monitor.update_capture_progress(capture_id, {
                'progress': 95,
                'stage': 'optimization',
                'message': 'Extracting trajectory data'
            })
            
            trajectory = await self._extract_trajectory_data(capture_id)
            if not trajectory:
                logger.error(f"STEP 4 FAILED: Could not extract trajectory")
                return None
            logger.info(f"STEP 4 SUCCESS: Trajectory extracted")
            
            # Step 4.5: Upload trajectory files to S3
            logger.info(f"STEP 4.5: Uploading trajectory files to S3...")
            await slam_progress_monitor.update_capture_progress(capture_id, {
                'progress': 98,
                'stage': 'optimization',
                'message': 'Uploading trajectory files to S3'
            })
            
            project_id = front_lens_video.get('project_id')
            s3_upload_result = await self._upload_trajectory_to_s3(capture_id, project_id)
            if s3_upload_result:
                trajectory['s3_files'] = s3_upload_result
                logger.info(f"STEP 4.5 SUCCESS: Trajectory files uploaded to S3")
            else:
                logger.warning(f"STEP 4.5 WARNING: S3 upload failed, continuing with processing")
            
            # Step 5: Cleanup
            logger.info(f"STEP 5: Cleaning up...")
            await self._cleanup_files(video_path, sequence_dir, capture_id)
            logger.info(f"STEP 5 SUCCESS: Cleanup completed")
            
            # Final progress update
            await slam_progress_monitor.update_capture_progress(capture_id, {
                'progress': 100,
                'stage': 'complete',
                'message': 'ORB-SLAM3 processing completed successfully'
            })
            
            logger.info(f"ORB-SLAM3 PROCESSING COMPLETED for capture {capture_id}")
            return trajectory
            
        except Exception as e:
            logger.error(f"ORB-SLAM3 CRITICAL ERROR for capture {capture_id}: {str(e)}")
            
            # Update progress with error
            await slam_progress_monitor.update_capture_progress(capture_id, {
                'progress': 0,
                'stage': 'failed',
                'message': f'Processing failed: {str(e)}'
            })
            
            return None
    
    async def _run_orbslam_with_progress(self, sequence_dir: str, capture_id: int) -> bool:
        """Run ORB-SLAM3 with real-time progress monitoring and improved timeout handling."""
        try:
            euroc_cam_dir = f"{sequence_dir}/mav0/cam0"
            timestamps_file = f"{euroc_cam_dir}/times.txt"
            
            # Verify files exist before running
            if not os.path.exists(timestamps_file):
                logger.error(f"Timestamps file not found: {timestamps_file}")
                return False
                
            data_dir = f"{euroc_cam_dir}/data"
            frame_count = len([f for f in os.listdir(data_dir) if f.endswith('.png')])
            if frame_count == 0:
                logger.error(f"No frames found in data directory: {data_dir}")
                return False
                
            logger.info(f"Found {frame_count} frames for processing")
            
            # Set total frames in progress monitor
            slam_progress_monitor.total_frames = frame_count
            
            # Calculate adaptive timeouts based on frame count and settings
            base_timeout_minutes = settings.orbslam_progress_timeout_minutes
            frames_per_minute = settings.orbslam_frames_per_minute_estimate
            estimated_minutes = max(base_timeout_minutes, frame_count / frames_per_minute)
            
            # Configurable timeouts with adaptive adjustment
            progress_timeout_minutes = int(estimated_minutes * 0.5)  # 50% of estimated time
            overall_timeout_minutes = int(estimated_minutes * 2)     # 200% of estimated time
            
            # Ensure minimum timeouts from settings
            progress_timeout_minutes = max(progress_timeout_minutes, settings.orbslam_progress_timeout_minutes)
            overall_timeout_minutes = max(overall_timeout_minutes, settings.orbslam_overall_timeout_minutes)
            
            logger.info(f"Adaptive timeouts - Progress: {progress_timeout_minutes}min, Overall: {overall_timeout_minutes}min")
            
            # Build command
            cmd = [
                self.mono_executable,
                self.vocabulary_path,
                self.config_path,
                sequence_dir,  # Base sequence directory containing mav0
                "mav0/cam0"    # Camera directory relative to sequence_dir
            ]
            
            # Set up headless environment
            env = os.environ.copy()
            env['DISPLAY'] = ''
            env['PANGOLIN_WINDOW_URI'] = 'headless://'
            # Debug the exact command and environment
            logger.info(f"DEBUG - Full command: {' '.join(cmd)}")
            logger.info(f"DEBUG - Working directory: {self.orbslam_path}")
            logger.info(f"DEBUG - Sequence dir exists: {os.path.exists(sequence_dir)}")
            logger.info(f"DEBUG - Timestamps file exists: {os.path.exists(timestamps_file)}")
            logger.info(f"DEBUG - Data dir contents: {os.listdir(data_dir)[:5]}")
            logger.info(f"DEBUG - Vocabulary file exists: {os.path.exists(self.vocabulary_path)}")
            logger.info(f"DEBUG - Config file exists: {os.path.exists(self.config_path)}")
            logger.info(f"DEBUG - Executable exists: {os.path.exists(self.mono_executable)}")

            # Test file readability
            try:
                with open(timestamps_file, 'r') as f:
                    first_lines = f.readlines()[:3]
                logger.info(f"DEBUG - First timestamp lines: {first_lines}")
            except Exception as e:
                logger.error(f"DEBUG - Cannot read timestamps file: {e}")

            # Test a few frame files
            try:
                frame_files = sorted([f for f in os.listdir(data_dir) if f.endswith('.png')])[:3]
                for frame_file in frame_files:
                    frame_path = os.path.join(data_dir, frame_file)
                    frame_size = os.path.getsize(frame_path)
                    logger.info(f"DEBUG - Frame {frame_file}: {frame_size} bytes")
            except Exception as e:
                logger.error(f"DEBUG - Cannot check frame files: {e}")

            # Test ORB-SLAM3 files
            try:
                with open(self.config_path, 'r') as f:
                    config_lines = f.readlines()[:5]
                logger.info(f"DEBUG - Config file first lines: {config_lines}")
            except Exception as e:
                logger.error(f"DEBUG - Cannot read config file: {e}")
            
            logger.info(f"Starting ORB-SLAM3 with improved progress monitoring...")
            logger.info(f"Command: {' '.join(cmd)}")
            logger.info(f"Total frames to process: {frame_count}")
            
            # Start the process
            process = subprocess.Popen(
                cmd, 
                cwd=self.orbslam_path,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,  # Combine stderr with stdout
                text=True,
                env=env,
                bufsize=1,  # Line buffered
                universal_newlines=True
            )
            
            # Monitor progress in real-time with improved timeout handling
            last_progress_update = time.time()
            last_output_time = time.time()
            progress_timeout_seconds = progress_timeout_minutes * 60
            overall_timeout_seconds = overall_timeout_minutes * 60
            
            # Progress tracking variables
            total_output_lines = 0
            last_frame_processed = 0
            consecutive_no_progress_count = 0
            
            while True:
                # Check if process has finished
                if process.poll() is not None:
                    break
                
                # Read output line by line
                try:
                    # Use select for non-blocking read (Unix only)
                    import select
                    ready, _, _ = select.select([process.stdout], [], [], 1.0)  # 1 second timeout
                    
                    if ready:
                        line = process.stdout.readline()
                        if line:
                            line = line.strip()
                            total_output_lines += 1
                            last_output_time = time.time()
                            
                            # Log output with reduced frequency to avoid log spam
                            if total_output_lines % 100 == 0 or 'error' in line.lower() or 'warning' in line.lower():
                                logger.info(f"ORB-SLAM3: {line}")
                            
                            # Extract progress information
                            progress_info = slam_progress_monitor.extract_progress_from_output(line)
                            if progress_info:
                                await slam_progress_monitor.update_capture_progress(capture_id, progress_info)
                                last_progress_update = time.time()
                                consecutive_no_progress_count = 0
                                
                                # Track frame progress
                                if 'frames_processed' in progress_info:
                                    current_frame = progress_info['frames_processed']
                                    if current_frame > last_frame_processed:
                                        last_frame_processed = current_frame
                                        logger.info(f"Progress: {current_frame}/{frame_count} frames processed")
                            else:
                                consecutive_no_progress_count += 1
                            
                        else:
                            # No more output, process might be done
                            break
                    
                    # Enhanced timeout checks with better logging
                    current_time = time.time()
                    time_since_progress = current_time - last_progress_update
                    time_since_output = current_time - last_output_time
                    
                    # Log periodic status updates
                    if int(current_time) % 300 == 0:  # Every 5 minutes
                        logger.info(f"ORB-SLAM3 Status - Time since progress: {time_since_progress/60:.1f}min, "
                                  f"Time since output: {time_since_output/60:.1f}min, "
                                  f"Consecutive no-progress: {consecutive_no_progress_count}")
                    
                    # Check for progress timeout (no meaningful progress)
                    if time_since_progress > progress_timeout_seconds:
                        logger.warning(f"ORB-SLAM3 progress timeout - no updates for {progress_timeout_minutes} minutes")
                        logger.warning(f"Last progress update: {time_since_progress/60:.1f} minutes ago")
                        logger.warning(f"Total output lines: {total_output_lines}")
                        logger.warning(f"Last frame processed: {last_frame_processed}/{frame_count}")
                        
                        # Try graceful termination first
                        try:
                            process.terminate()
                            await asyncio.sleep(10)  # Wait for graceful shutdown
                            if process.poll() is None:
                                logger.warning("Force killing ORB-SLAM3 process")
                                process.kill()
                        except Exception as kill_error:
                            logger.error(f"Error terminating process: {str(kill_error)}")
                            process.kill()
                        
                        return False
                        
                    # Check for overall timeout (process running too long)
                    if time_since_progress > overall_timeout_seconds:
                        logger.error(f"ORB-SLAM3 overall timeout after {overall_timeout_minutes} minutes")
                        logger.error(f"Process has been running too long without completion")
                        
                        try:
                            process.terminate()
                            await asyncio.sleep(10)
                            if process.poll() is None:
                                process.kill()
                        except Exception as kill_error:
                            logger.error(f"Error terminating process: {str(kill_error)}")
                            process.kill()
                        
                        return False
                    
                    # Check for complete output silence (no output at all)
                    silent_timeout_seconds = settings.orbslam_silent_timeout_minutes * 60
                    if time_since_output > silent_timeout_seconds:
                        logger.warning(f"ORB-SLAM3 silent timeout - no output for {settings.orbslam_silent_timeout_minutes} minutes")
                        logger.warning(f"Process may be stuck or crashed")
                        logger.warning(f"Total output lines so far: {total_output_lines}")
                        logger.warning(f"Last frame processed: {last_frame_processed}/{frame_count}")
                        
                        # Check if process is still running
                        if process.poll() is None:
                            logger.warning(f"Process is still running but producing no output")
                        else:
                            logger.warning(f"Process has already terminated with return code: {process.returncode}")
                        
                        try:
                            process.terminate()
                            await asyncio.sleep(5)
                            if process.poll() is None:
                                logger.warning("Force killing ORB-SLAM3 process")
                                process.kill()
                        except Exception as kill_error:
                            logger.error(f"Error terminating process: {str(kill_error)}")
                            process.kill()
                        
                        return False
                    
                    # Small delay to prevent busy waiting
                    await asyncio.sleep(0.1)
                    
                except Exception as read_error:
                    logger.warning(f"Error reading ORB-SLAM3 output: {str(read_error)}")
                    break
            
            # Get final return code
            return_code = process.poll()
            logger.info(f"ORB-SLAM3 process finished with return code: {return_code}")
            logger.info(f"Total output lines processed: {total_output_lines}")
            
            # Check for trajectory files in ORB-SLAM3 base directory
            trajectory_files = [
                f"{self.orbslam_path}/KeyFrameTrajectory.txt",
                f"{self.orbslam_path}/CameraTrajectory.txt"
            ]
            
            found_files = []
            for traj_file in trajectory_files:
                if os.path.exists(traj_file):
                    size = os.path.getsize(traj_file)
                    logger.info(f"Trajectory file found: {traj_file} ({size} bytes)")
                    found_files.append(traj_file)
            
            if found_files:
                logger.info(f"ORB-SLAM3 completed successfully with {len(found_files)} trajectory files")
                return True
            else:
                logger.error(f"No trajectory files generated")
                logger.error(f"Process return code: {return_code}")
                logger.error(f"Total output lines: {total_output_lines}")
                return False
                
        except Exception as e:
            logger.error(f"ORB-SLAM3 execution with progress monitoring failed: {str(e)}")
            return False
    
    # Keep all other methods unchanged from the original file
    async def _download_video_to_server(self, s3_url: str, capture_id: int) -> Optional[str]:
        """Download video to server."""
        try:
            # Create video directory
            video_dir = f"{self.orbslam_path}/capture_{capture_id}_video"
            os.makedirs(video_dir, exist_ok=True)
            
            video_path = f"{video_dir}/input_video.mp4"
            
            logger.info(f"Downloading from S3...")
            logger.info(f"Target: {video_path}")
            
            response = requests.get(s3_url, stream=True)
            response.raise_for_status()
            
            total_size = int(response.headers.get('content-length', 0))
            downloaded = 0
            
            with open(video_path, 'wb') as f:
                for chunk in response.iter_content(chunk_size=8192):
                    f.write(chunk)
                    downloaded += len(chunk)
                    
                    # Log progress every 50MB
                    if downloaded % (50 * 1024 * 1024) == 0:
                        progress = (downloaded / total_size * 100) if total_size > 0 else 0
                        logger.info(f"Download: {progress:.1f}% ({downloaded / (1024*1024):.1f}MB)")
            
            final_size = os.path.getsize(video_path)
            logger.info(f"Download complete: {final_size / (1024*1024):.2f} MB")
            
            return video_path
            
        except Exception as e:
            logger.error(f"Download failed: {str(e)}")
            return None
    
    async def _create_sequence_directory(self, video_path: str, capture_id: int) -> Optional[str]:
        """Create EuRoC format sequence directory for mono_euroc."""
        try:
            sequence_dir = f"{self.orbslam_path}/capture_{capture_id}_sequence"
            euroc_dir = f"{sequence_dir}/mav0/cam0"
            data_dir = f"{euroc_dir}/data"
            
            # Clean up any existing directory first
            if os.path.exists(sequence_dir):
                shutil.rmtree(sequence_dir)
            
            # Create the directory structure
            os.makedirs(data_dir, exist_ok=True)
            
            logger.info(f"Converting video to EuRoC format...")
            logger.info(f"Data directory: {data_dir}")
            
            # Extract frames from video to data directory
            frames_cmd = [
                "ffmpeg", "-y", "-i", video_path, "-q:v", "2", 
                f"{data_dir}/%010d.png"
            ]
            
            result = subprocess.run(frames_cmd, capture_output=True, text=True)
            if result.returncode != 0:
                logger.error(f"Frame extraction failed: {result.stderr}")
                return None
            
            # Get video framerate
            fps_cmd = [
                "ffprobe", "-v", "quiet", "-select_streams", "v:0",
                "-show_entries", "stream=r_frame_rate", "-of", "csv=s=x:p=0", video_path
            ]
            fps_result = subprocess.run(fps_cmd, capture_output=True, text=True)
            
            if fps_result.returncode == 0 and fps_result.stdout.strip():
                fps_str = fps_result.stdout.strip()
                if '/' in fps_str:
                    num, den = fps_str.split('/')
                    fps = float(num) / float(den)
                else:
                    fps = float(fps_str)
            else:
                fps = 30.0  # Default fallback
            
            # FIXED: Create timestamps file in cam0 directory
            timestamps_file = f"{euroc_dir}/times.txt"  # Change from data.csv
            with open(timestamps_file, 'w') as f:
                timestamp = 0
                increment = int(1000000000 / fps)  # nanoseconds
                
                frame_files = sorted([f for f in os.listdir(data_dir) if f.endswith('.png')])
                
                for i, frame_file in enumerate(frame_files):
                    # EuRoC format expects just timestamps, one per line
                    f.write(f"{timestamp / 1000000000:.9f}\n")  # Convert to seconds with nanosecond precision
                    timestamp += increment
                        
            logger.info(f"EuRoC conversion complete: {len(frame_files)} frames at {fps:.2f}fps")
            logger.info(f"Sequence directory: {euroc_dir}")
            logger.info(f"Timestamps file: {timestamps_file}")
            
            return sequence_dir
            
        except Exception as e:
            logger.error(f"EuRoC conversion failed: {str(e)}")
            return None
        
    async def _run_orbslam(self, sequence_dir: str, capture_id: int) -> bool:
        """Run ORB-SLAM3 with EuRoC format in headless mode."""
        try:
            euroc_cam_dir = f"{sequence_dir}/mav0/cam0"
            timestamps_file = f"{euroc_cam_dir}/times.txt"
            
            # Verify files exist before running
            if not os.path.exists(timestamps_file):
                logger.error(f"Timestamps file not found: {timestamps_file}")
                return False
                
            data_dir = f"{euroc_cam_dir}/data"
            frame_count = len([f for f in os.listdir(data_dir) if f.endswith('.png')])
            if frame_count == 0:
                logger.error(f"No frames found in data directory: {data_dir}")
                return False
                
            logger.info(f"Found {frame_count} frames for processing")
            
            # Debug: Verify directory structure
            logger.info(f"Directory structure verification:")
            logger.info(f"  Sequence dir: {sequence_dir}")
            logger.info(f"  Cam dir: {euroc_cam_dir}")
            logger.info(f"  Data dir: {data_dir}")
            logger.info(f"  Timestamps: {timestamps_file}")
            logger.info(f"  Sample frames: {sorted([f for f in os.listdir(data_dir) if f.endswith('.png')])[:5]}")
            
            # Fix: ORB-SLAM3 mono_euroc expects: executable vocab config sequence_dir camera_dir
            # sequence_dir should be the base directory containing mav0
            # camera_dir should be the specific camera directory (mav0/cam0)
            cmd = [
                self.mono_executable,
                self.vocabulary_path,
                self.config_path,
                sequence_dir,  # Base sequence directory containing mav0
                "mav0/cam0"    # Camera directory relative to sequence_dir
            ]
            
            # Set up headless environment
            env = os.environ.copy()
            env['DISPLAY'] = ''
            env['PANGOLIN_WINDOW_URI'] = 'headless://'
            
            logger.info(f"Starting ORB-SLAM3 with EuRoC format (headless)...")
            logger.info(f"Command: {' '.join(cmd)}")
            logger.info(f"Working directory: {self.orbslam_path}")
            logger.info(f"Sequence directory: {sequence_dir}")
            logger.info(f"Camera directory: mav0/cam0")
            logger.info(f"Timestamps file: {timestamps_file}")
            
            result = subprocess.run(
                cmd, 
                cwd=self.orbslam_path,
                capture_output=True, 
                text=True,
                timeout=72000,  # Increased timeout to 20 hours (72000 seconds)
                env=env  # Use headless environment
            )
            
            logger.info(f"ORB-SLAM3 return code: {result.returncode}")
            logger.info(f"ORB-SLAM3 stdout: {result.stdout}")
            if result.stderr:
                logger.error(f"ORB-SLAM3 stderr: {result.stderr}")
            
            # Check for trajectory files in ORB-SLAM3 base directory
            trajectory_files = [
                f"{self.orbslam_path}/KeyFrameTrajectory.txt",
                f"{self.orbslam_path}/CameraTrajectory.txt"
            ]
            
            found_files = []
            for traj_file in trajectory_files:
                if os.path.exists(traj_file):
                    size = os.path.getsize(traj_file)
                    logger.info(f"Trajectory file found: {traj_file} ({size} bytes)")
                    found_files.append(traj_file)
            
            if found_files:
                logger.info(f"ORB-SLAM3 completed successfully with {len(found_files)} trajectory files")
                return True
            else:
                logger.error(f"No trajectory files generated")
                return False
                
        except subprocess.TimeoutExpired:
            logger.error(f"ORB-SLAM3 execution timed out after 72000 seconds (20 hours)")
            return False
        except Exception as e:
            logger.error(f"ORB-SLAM3 execution failed: {str(e)}")
            return False
    
    async def _upload_trajectory_to_s3(self, capture_id: int, project_id: int) -> Optional[Dict]:
        """Upload trajectory files to S3 and return URLs."""
        try:
            # Define S3 paths
            s3_prefix = f"{settings.s3_prefix}{project_id}/captures/{capture_id}/trajectories/"
            timestamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
            
            # 🔻 CHANGED: Removed 'camera_trajectory' to only upload the keyframe file
            trajectory_files = {
                'keyframe_trajectory': f"{self.orbslam_path}/KeyFrameTrajectory.txt"
            }
            
            uploaded_files = {}
            
            for file_type, local_path in trajectory_files.items():
                if os.path.exists(local_path):
                    # Generate unique S3 key
                    s3_key = f"{s3_prefix}{file_type}_{timestamp}.txt"
                    
                    try:
                        # Upload to S3
                        self.s3_client.upload_file(
                            local_path, 
                            settings.s3_bucket_name, 
                            s3_key,
                            ExtraArgs={'ACL': 'public-read'}  # Make publicly accessible
                        )
                        
                        # Generate public URL
                        public_url = f"https://{settings.s3_bucket_name}.s3.{settings.aws_region}.amazonaws.com/{s3_key}"
                        
                        uploaded_files[file_type] = {
                            's3_key': s3_key,
                            's3_url': public_url,
                            'file_size': os.path.getsize(local_path),
                            'upload_timestamp': datetime.now(timezone.utc).isoformat()
                        }
                        
                        logger.info(f"Uploaded {file_type} to S3: {public_url}")
                        
                    except ClientError as e:
                        logger.error(f"Failed to upload {file_type} to S3: {str(e)}")
                        continue
                else:
                    logger.warning(f"Trajectory file not found: {local_path}")
            
            if uploaded_files:
                # Also create and upload JSON trajectory data
                json_trajectory = await self._create_json_trajectory(capture_id)
                if json_trajectory:
                    json_s3_key = f"{s3_prefix}trajectory_data_{timestamp}.json"
                    
                    # Save JSON to temporary file
                    temp_json_path = f"/tmp/trajectory_{capture_id}_{timestamp}.json"
                    with open(temp_json_path, 'w') as f:
                        json.dump(json_trajectory, f, indent=2)
                    
                    try:
                        self.s3_client.upload_file(
                            temp_json_path,
                            settings.s3_bucket_name,
                            json_s3_key,
                            ExtraArgs={'ACL': 'public-read', 'ContentType': 'application/json'}
                        )
                        
                        json_public_url = f"https://{settings.s3_bucket_name}.s3.{settings.aws_region}.amazonaws.com/{json_s3_key}"
                        
                        uploaded_files['trajectory_json'] = {
                            's3_key': json_s3_key,
                            's3_url': json_public_url,
                            'file_size': os.path.getsize(temp_json_path),
                            'upload_timestamp': datetime.now(timezone.utc).isoformat()
                        }
                        
                        # Clean up temp file
                        os.remove(temp_json_path)
                        
                        logger.info(f"Uploaded JSON trajectory to S3: {json_public_url}")
                        
                    except ClientError as e:
                        logger.error(f"Failed to upload JSON trajectory to S3: {str(e)}")
            
            return uploaded_files if uploaded_files else None
            
        except Exception as e:
            logger.error(f"S3 trajectory upload failed: {str(e)}")
            return None

    async def _create_json_trajectory(self, capture_id: int) -> Optional[Dict]:
        """Create comprehensive JSON trajectory data from keyframes."""
        try:
            trajectory_data = await self._extract_trajectory_data(capture_id)
            if not trajectory_data:
                return None
            
            # 🔻 CHANGED: Use "keyframe_trajectory" as the source for all data and stats
            keyframe_points = trajectory_data.get("keyframe_trajectory", [])

            # Add additional metadata
            enhanced_trajectory = {
                "metadata": {
                    "capture_id": capture_id,
                    "processing_timestamp": datetime.now(timezone.utc).isoformat(),
                    "orbslam_version": "ORB-SLAM3",
                    "coordinate_system": "camera_frame",
                    "units": {
                        "position": "meters",
                        "orientation": "quaternion",
                        "timestamp": "seconds"
                    }
                },
                "trajectory": keyframe_points,
                "statistics": {
                    "total_keyframes": len(keyframe_points),
                    "duration_seconds": 0,
                    "total_distance_meters": 0
                },
                "processing_info": trajectory_data.get("processing_info", {})
            }
            
            # Calculate statistics if points exist
            if keyframe_points:
                # Duration
                if len(keyframe_points) > 1:
                    enhanced_trajectory["statistics"]["duration_seconds"] = keyframe_points[-1]["timestamp"] - keyframe_points[0]["timestamp"]
                
                # Total distance
                total_distance = 0
                for i in range(1, len(keyframe_points)):
                    prev_point = keyframe_points[i-1]
                    curr_point = keyframe_points[i]
                    
                    dx = curr_point["x"] - prev_point["x"]
                    dy = curr_point["y"] - prev_point["y"]
                    dz = curr_point["z"] - prev_point["z"]
                    
                    distance = (dx**2 + dy**2 + dz**2)**0.5
                    total_distance += distance
                
                enhanced_trajectory["statistics"]["total_distance_meters"] = round(total_distance, 3)
            
            return enhanced_trajectory
            
        except Exception as e:
            logger.error(f"JSON trajectory creation failed: {str(e)}")
            return None
    
    async def _extract_trajectory_data(self, capture_id: int) -> Optional[Dict]:
        """Extract keyframe trajectory data."""
        try:
            # 🔻 CHANGED: Point to the KeyFrameTrajectory.txt file
            trajectory_file = f"{self.orbslam_path}/KeyFrameTrajectory.txt"
            
            if not os.path.exists(trajectory_file):
                logger.error(f"KeyFrame Trajectory file not found: {trajectory_file}")
                return None
            
            # 🔻 CHANGED: Update the dictionary key to be more specific
            trajectory_data = {
                "keyframe_trajectory": [],
                "processing_info": {
                    "capture_id": capture_id,
                    "processed_at": datetime.now(timezone.utc).isoformat(),
                    "environment": settings.environment
                }
            }
            
            with open(trajectory_file, 'r') as f:
                lines = f.readlines()
            
            points = []
            for line in lines:
                if line.strip() and not line.startswith('#'):
                    parts = line.strip().split()
                    if len(parts) >= 8: # Keyframes have 8 parts (timestamp + 7 values)
                        try:
                            point = {
                                "timestamp": float(parts[0]),
                                "x": float(parts[1]),
                                "y": float(parts[2]),
                                "z": float(parts[3]),
                                "qx": float(parts[4]),
                                "qy": float(parts[5]),
                                "qz": float(parts[6]),
                                "qw": float(parts[7])
                            }
                            points.append(point)
                        except ValueError:
                            continue
            
            # 🔻 CHANGED: Assign points to the correct key
            trajectory_data["keyframe_trajectory"] = points
            
            if len(points) > 0:
                logger.info(f"Extracted {len(points)} keyframe trajectory points")
                return trajectory_data
            else:
                logger.error(f"No valid keyframe trajectory points found")
                return None
                
        except Exception as e:
            logger.error(f"Trajectory extraction failed: {str(e)}")
            return None
    
    async def _cleanup_partial_results(self, capture_id: int):
        """Clean up partial ORB-SLAM3 results from failed attempts."""
        try:
            # Clean up trajectory files that might be incomplete
            trajectory_files = [
                f"{self.orbslam_path}/KeyFrameTrajectory.txt",
                f"{self.orbslam_path}/CameraTrajectory.txt"
            ]
            
            for traj_file in trajectory_files:
                if os.path.exists(traj_file):
                    try:
                        os.remove(traj_file)
                        logger.info(f"Cleaned partial trajectory file: {traj_file}")
                    except Exception as e:
                        logger.warning(f"Could not clean trajectory file {traj_file}: {str(e)}")
            
            # DO NOT clean up sequence directory on retries - it's needed for the retry!
            # Only clean up video directory if it exists
            video_dir = f"{self.orbslam_path}/capture_{capture_id}_video"
            if os.path.exists(video_dir):
                try:
                    shutil.rmtree(video_dir)
                    logger.info(f"Cleaned video directory: {video_dir}")
                except Exception as e:
                    logger.warning(f"Could not clean video directory {video_dir}: {str(e)}")
                        
        except Exception as e:
            logger.warning(f"Partial cleanup warning: {str(e)}")

    async def _cleanup_files(self, video_path: str, sequence_dir: str, capture_id: int):
        """Clean up temporary files."""
        try:
            if video_path and os.path.exists(os.path.dirname(video_path)):
                shutil.rmtree(os.path.dirname(video_path))
                logger.info(f"Cleaned video directory")
            
            if sequence_dir and os.path.exists(sequence_dir):
                shutil.rmtree(sequence_dir)
                logger.info(f"Cleaned sequence directory")
                
        except Exception as e:
            logger.warning(f"Cleanup warning: {str(e)}")


# Create instance
orbslam_processor = ORBSLAMProcessor()