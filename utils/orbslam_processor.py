import os
import json
import subprocess
import tempfile
import requests
import shutil
import boto3
from botocore.exceptions import ClientError
import uuid
from datetime import datetime
from typing import Dict, Any, Optional
from utils.logger import logger
from settings import settings


class ORBSLAMProcessor:
    """ORB-SLAM3 processor that adapts to different environments using settings."""
    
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
        """Process front lens video with ORB-SLAM3."""
        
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
                    "processed_at": datetime.now().isoformat()
                }
            }
        
        # ORB-SLAM3 is available, proceed with processing
        logger.info(f"Starting ORB-SLAM3 processing for capture {capture_id}")
        logger.info(f"Video: {front_lens_video.get('file_name', 'unknown')}")
        logger.info(f"Environment: {settings.environment}")
        
        try:
            # Step 1: Download video from S3 to server
            logger.info(f"STEP 1: Downloading video from S3...")
            video_path = await self._download_video_to_server(front_lens_video['s3_url'], capture_id)
            if not video_path:
                logger.error(f"STEP 1 FAILED: Could not download video")
                return None
            logger.info(f"STEP 1 SUCCESS: Video saved to {video_path}")
            
            # Step 2: Create sequence directory
            logger.info(f"STEP 2: Creating sequence directory...")
            sequence_dir = await self._create_sequence_directory(video_path, capture_id)
            if not sequence_dir:
                logger.error(f"STEP 2 FAILED: Could not create sequence")
                return None
            logger.info(f"STEP 2 SUCCESS: Sequence ready at {sequence_dir}")
            
            # Step 3: Run ORB-SLAM3
            logger.info(f"STEP 3: Running ORB-SLAM3...")
            success = await self._run_orbslam(sequence_dir, capture_id)
            if not success:
                logger.error(f"STEP 3 FAILED: ORB-SLAM3 processing failed")
                return None
            logger.info(f"STEP 3 SUCCESS: ORB-SLAM3 completed")
            
            # Step 4: Extract trajectory data
            logger.info(f"STEP 4: Extracting trajectory data...")
            trajectory = await self._extract_trajectory_data(capture_id)
            if not trajectory:
                logger.error(f"STEP 4 FAILED: Could not extract trajectory")
                return None
            logger.info(f"STEP 4 SUCCESS: Trajectory extracted")
            
            # Step 4.5: Upload trajectory files to S3
            logger.info(f"STEP 4.5: Uploading trajectory files to S3...")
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
            
            logger.info(f"ORB-SLAM3 PROCESSING COMPLETED for capture {capture_id}")
            return trajectory
            
        except Exception as e:
            logger.error(f"ORB-SLAM3 CRITICAL ERROR for capture {capture_id}: {str(e)}")
            return None
    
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
            
            # Create timestamps file in cam0 directory (NOT in data directory)
            timestamps_file = f"{euroc_dir}/data.csv"
            with open(timestamps_file, 'w') as f:
                # Remove header line - ORB-SLAM3 expects only data lines
                timestamp = 0
                increment = int(1000000000 / fps)  # nanoseconds between frames
                
                # Get list of generated frames
                frame_files = sorted([f for f in os.listdir(data_dir) if f.endswith('.png')])
                
                for frame_file in frame_files:
                    f.write(f"{timestamp},{frame_file}\n")
                    timestamp += increment
            
            logger.info(f"EuRoC conversion complete: {len(frame_files)} frames at {fps:.2f}fps")
            logger.info(f"Sequence directory: {euroc_dir}")
            logger.info(f"Timestamps file: {timestamps_file}")
            logger.info(f"Sample timestamps: {[f'{timestamp},{frame_file}' for timestamp, frame_file in zip(range(0, len(frame_files) * int(1000000000 / fps), int(1000000000 / fps)), frame_files[:3])]}")
            
            return sequence_dir
            
        except Exception as e:
            logger.error(f"EuRoC conversion failed: {str(e)}")
            return None
    
    async def _run_orbslam(self, sequence_dir: str, capture_id: int) -> bool:
        """Run ORB-SLAM3 with EuRoC format in headless mode."""
        try:
            euroc_cam_dir = f"{sequence_dir}/mav0/cam0"
            timestamps_file = f"{euroc_cam_dir}/data.csv"
            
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
                timeout=600,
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
            logger.error(f"ORB-SLAM3 execution timed out after 600 seconds")
            return False
        except Exception as e:
            logger.error(f"ORB-SLAM3 execution failed: {str(e)}")
            return False
    
    async def _upload_trajectory_to_s3(self, capture_id: int, project_id: int) -> Optional[Dict]:
        """Upload trajectory files to S3 and return URLs."""
        try:
            # Define S3 paths
            s3_prefix = f"{settings.s3_prefix}{project_id}/captures/{capture_id}/trajectories/"
            timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
            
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
                            'upload_timestamp': datetime.now().isoformat()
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
                            'upload_timestamp': datetime.now().isoformat()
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
                    "processing_timestamp": datetime.now().isoformat(),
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
                    "processed_at": datetime.now().isoformat(),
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