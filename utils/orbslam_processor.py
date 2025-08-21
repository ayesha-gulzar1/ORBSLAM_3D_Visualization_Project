"""
ORB-SLAM3 processor that uses settings for environment detection
"""

import os
import json
import subprocess
import tempfile
import requests
import shutil
from datetime import datetime
from typing import Dict, Any, Optional
from utils.logger import logger
from settings import settings  # Import your settings


class ORBSLAMProcessor:
    """ORB-SLAM3 processor that adapts to different environments using settings."""
    
    def __init__(self):
        # Use settings to determine ORB-SLAM3 availability
        if settings.orbslam_available:
            # ✅ ORB-SLAM3 is available (Ubuntu server)
            self.orbslam_path = settings.orbslam_base_path
            self.vocabulary_path = settings.orbslam_vocabulary
            self.config_path = settings.orbslam_config
            self.mono_executable = settings.orbslam_executable
            self.convert_script = settings.orbslam_convert_script
            
            logger.info(f"🔧 ORB-SLAM3 Configuration ({settings.environment}):")
            logger.info(f"   📁 Base path: {self.orbslam_path}")
            logger.info(f"   📚 Vocabulary: {self.vocabulary_path}")
            logger.info(f"   ⚙️  Config: {self.config_path}")
            logger.info(f"   🚀 Executable: {self.mono_executable}")
            
            # Validate paths only if ORB-SLAM3 is supposed to be available
            self._validate_paths()
        else:
            # ⚠️ ORB-SLAM3 not available (local development)
            logger.info(f"⚠️  ORB-SLAM3 not available on {settings.environment}")
            logger.info(f"⚠️  ORB-SLAM3 processing will be gracefully disabled")
            self.orbslam_path = None
        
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
            logger.error(f"❌ ORB-SLAM3 setup incomplete on {settings.environment}")
        
    async def process_video(self, front_lens_video: Dict, capture_id: int) -> Optional[Dict]:
        """Process front lens video with ORB-SLAM3."""
        
        # ✅ Check if ORB-SLAM3 is available before processing
        if not settings.orbslam_available:
            logger.info(f"⚠️  ORB-SLAM3 not available on {settings.environment}")
            logger.info(f"⚠️  Skipping ORB-SLAM3 processing for capture {capture_id}")
            logger.info(f"📹 Video: {front_lens_video.get('file_name', 'unknown')} - uploaded successfully but not processed")
            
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
        
        # ✅ ORB-SLAM3 is available, proceed with processing
        logger.info(f"🚀 Starting ORB-SLAM3 processing for capture {capture_id}")
        logger.info(f"📹 Video: {front_lens_video.get('file_name', 'unknown')}")
        logger.info(f"🌍 Environment: {settings.environment}")
        
        try:
            # Step 1: Download video from S3 to server
            logger.info(f"📥 STEP 1: Downloading video from S3...")
            video_path = await self._download_video_to_server(front_lens_video['s3_url'], capture_id)
            if not video_path:
                logger.error(f"❌ STEP 1 FAILED: Could not download video")
                return None
            logger.info(f"✅ STEP 1 SUCCESS: Video saved to {video_path}")
            
            # Step 2: Create sequence directory
            logger.info(f"📁 STEP 2: Creating sequence directory...")
            sequence_dir = await self._create_sequence_directory(video_path, capture_id)
            if not sequence_dir:
                logger.error(f"❌ STEP 2 FAILED: Could not create sequence")
                return None
            logger.info(f"✅ STEP 2 SUCCESS: Sequence ready at {sequence_dir}")
            
            # Step 3: Run ORB-SLAM3
            logger.info(f"🧠 STEP 3: Running ORB-SLAM3...")
            success = await self._run_orbslam(sequence_dir, capture_id)
            if not success:
                logger.error(f"❌ STEP 3 FAILED: ORB-SLAM3 processing failed")
                return None
            logger.info(f"✅ STEP 3 SUCCESS: ORB-SLAM3 completed")
            
            # Step 4: Extract trajectory data
            logger.info(f"📄 STEP 4: Extracting trajectory data...")
            trajectory = await self._extract_trajectory_data(capture_id)
            if not trajectory:
                logger.error(f"❌ STEP 4 FAILED: Could not extract trajectory")
                return None
            logger.info(f"✅ STEP 4 SUCCESS: Trajectory extracted")
            
            # Step 5: Cleanup
            logger.info(f"🧹 STEP 5: Cleaning up...")
            await self._cleanup_files(video_path, sequence_dir, capture_id)
            logger.info(f"✅ STEP 5 SUCCESS: Cleanup completed")
            
            logger.info(f"🎉 ORB-SLAM3 PROCESSING COMPLETED for capture {capture_id}")
            return trajectory
            
        except Exception as e:
            logger.error(f"❌ ORB-SLAM3 CRITICAL ERROR for capture {capture_id}: {str(e)}")
            return None
    
    async def _download_video_to_server(self, s3_url: str, capture_id: int) -> Optional[str]:
        """Download video to server."""
        try:
            # Create video directory
            video_dir = f"{self.orbslam_path}/capture_{capture_id}_video"
            os.makedirs(video_dir, exist_ok=True)
            
            video_path = f"{video_dir}/input_video.mp4"
            
            logger.info(f"🌐 Downloading from S3...")
            logger.info(f"📁 Target: {video_path}")
            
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
                        logger.info(f"📥 Download: {progress:.1f}% ({downloaded / (1024*1024):.1f}MB)")
            
            final_size = os.path.getsize(video_path)
            logger.info(f"✅ Download complete: {final_size / (1024*1024):.2f} MB")
            
            return video_path
            
        except Exception as e:
            logger.error(f"❌ Download failed: {str(e)}")
            return None
    
    async def _create_sequence_directory(self, video_path: str, capture_id: int) -> Optional[str]:
        """Create sequence directory."""
        try:
            sequence_dir = f"{self.orbslam_path}/capture_{capture_id}_sequence"
            os.makedirs(sequence_dir, exist_ok=True)
            
            # Copy video to sequence directory
            target_video = f"{sequence_dir}/video.mp4"
            shutil.copy2(video_path, target_video)
            
            logger.info(f"📁 Sequence directory: {sequence_dir}")
            logger.info(f"📹 Video copied to: {target_video}")
            
            return sequence_dir
            
        except Exception as e:
            logger.error(f"❌ Sequence creation failed: {str(e)}")
            return None
    
    async def _run_orbslam(self, sequence_dir: str, capture_id: int) -> bool:
        """Run ORB-SLAM3."""
        try:
            video_file = f"{sequence_dir}/video.mp4"
            
            cmd = [
                self.mono_executable,
                self.vocabulary_path,
                self.config_path,
                video_file
            ]
            
            logger.info(f"🧠 Starting ORB-SLAM3...")
            logger.info(f"🚀 Command: {' '.join(cmd)}")
            
            result = subprocess.run(
                cmd, 
                cwd=self.orbslam_path,
                capture_output=True, 
                text=True,
                timeout=300
            )
            
            logger.info(f"🔄 ORB-SLAM3 return code: {result.returncode}")
            
            # Check for trajectory files
            trajectory_files = [
                f"{self.orbslam_path}/KeyFrameTrajectory.txt",
                f"{self.orbslam_path}/CameraTrajectory.txt"
            ]
            
            for traj_file in trajectory_files:
                if os.path.exists(traj_file):
                    size = os.path.getsize(traj_file)
                    logger.info(f"✅ Trajectory file: {traj_file} ({size} bytes)")
                    return True
            
            logger.error(f"❌ No trajectory files generated")
            return False
                
        except Exception as e:
            logger.error(f"❌ ORB-SLAM3 execution failed: {str(e)}")
            return False
    
    async def _extract_trajectory_data(self, capture_id: int) -> Optional[Dict]:
        """Extract trajectory data."""
        try:
            trajectory_file = f"{self.orbslam_path}/CameraTrajectory.txt"
            
            if not os.path.exists(trajectory_file):
                logger.error(f"❌ Trajectory file not found: {trajectory_file}")
                return None
            
            trajectory_data = {
                "camera_trajectory": [],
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
                    if len(parts) >= 7:
                        try:
                            point = {
                                "timestamp": float(parts[0]),
                                "x": float(parts[1]),
                                "y": float(parts[2]),
                                "z": float(parts[3]),
                                "qx": float(parts[4]),
                                "qy": float(parts[5]),
                                "qz": float(parts[6]),
                                "qw": float(parts[7]) if len(parts) > 7 else 1.0
                            }
                            points.append(point)
                        except ValueError:
                            continue
            
            trajectory_data["camera_trajectory"] = points
            
            if len(points) > 0:
                logger.info(f"✅ Extracted {len(points)} trajectory points")
                return trajectory_data
            else:
                logger.error(f"❌ No valid trajectory points found")
                return None
                
        except Exception as e:
            logger.error(f"❌ Trajectory extraction failed: {str(e)}")
            return None
    
    async def _cleanup_files(self, video_path: str, sequence_dir: str, capture_id: int):
        """Clean up temporary files."""
        try:
            if video_path and os.path.exists(os.path.dirname(video_path)):
                shutil.rmtree(os.path.dirname(video_path))
                logger.info(f"🧹 Cleaned video directory")
            
            if sequence_dir and os.path.exists(sequence_dir):
                shutil.rmtree(sequence_dir)
                logger.info(f"🧹 Cleaned sequence directory")
                
        except Exception as e:
            logger.warning(f"⚠️ Cleanup warning: {str(e)}")


# Create instance
orbslam_processor = ORBSLAMProcessor()