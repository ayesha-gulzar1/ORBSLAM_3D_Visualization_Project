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
            r'Frame\s*(\d+)\s*/\s*(\d+)',
            r'Processing frame:\s*(\d+)\s*of\s*(\d+)',
            r'Processed\s*(\d+)\s*frames',
            r'KeyFrame\s*(\d+)\s*created',
            r'Map points:\s*(\d+)',
            r'Tracking.*?(\d+)%',
            r'Bundle Adjustment.*?(\d+)%',
            r'Loop Closure.*?(\d+)%',
        ]
        self.stage_weights = {
            'initialization': 10, 'tracking': 60, 'mapping': 20, 'optimization': 10
        }
        self.current_stage = 'initialization'
    
    def extract_progress_from_output(self, output_line: str) -> Optional[Dict[str, Any]]:
        output_lower = output_line.lower().strip()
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
        
        for pattern in self.progress_patterns:
            match = re.search(pattern, output_lower, re.IGNORECASE)
            if match:
                if len(match.groups()) == 2:
                    current, total = int(match.group(1)), int(match.group(2))
                    if total > 0:
                        frame_progress = (current / total) * 100
                        overall_progress = self._calculate_overall_progress(frame_progress)
                        return {'stage': self.current_stage, 'progress': min(overall_progress, 99), 'frames_processed': current, 'total_frames': total, 'message': f'Processing frame {current}/{total}'}
                elif len(match.groups()) == 1:
                    value = int(match.group(1))
                    if 'keyframe' in output_lower:
                        keyframe_progress = min((value / 50) * 100, 95)
                        overall_progress = self._calculate_overall_progress(keyframe_progress)
                        return {'stage': self.current_stage, 'progress': min(overall_progress, 99), 'keyframes': value, 'message': f'{value} keyframes created'}
        return None
    
    def _calculate_overall_progress(self, stage_progress: float) -> int:
        stage_start_percent = {'initialization': 0, 'tracking': 10, 'mapping': 70, 'optimization': 90}
        start_percent = stage_start_percent.get(self.current_stage, 0)
        stage_weight = self.stage_weights.get(self.current_stage, 10)
        progress_in_stage = (stage_progress / 100) * stage_weight
        overall_progress = start_percent + progress_in_stage
        return min(int(overall_progress), 99)
    
    async def update_capture_progress(self, capture_id: int, progress_info: Dict[str, Any]):
        db = None
        try:
            from database import get_db; from tables import Capture
            db = next(get_db())
            capture = db.query(Capture).filter(Capture.id == capture_id).first()
            if capture:
                old_progress = getattr(capture, 'orbslam_progress', 0) or 0
                capture.orbslam_progress = progress_info.get('progress', old_progress)
                capture.orbslam_keyframes = progress_info.get('keyframes', capture.orbslam_keyframes or 0)
                capture.orbslam_stage = progress_info.get('stage', 'processing')
                db.commit()
                logger.info(f"SLAM PROGRESS UPDATE: Capture {capture_id} = {old_progress}% → {capture.orbslam_progress}% [{capture.orbslam_stage}]")
        except Exception as e:
            logger.error(f"SLAM PROGRESS UPDATE FAILED: Capture {capture_id} - {str(e)}")
        finally:
            if db: db.close()

slam_progress_monitor = SLAMProgressMonitor()

class ORBSLAMProcessor:
    def __init__(self):
        if settings.orbslam_available:
            self.orbslam_path = settings.orbslam_base_path
            self.vocabulary_path = settings.orbslam_vocabulary
            self.config_path = settings.orbslam_config
            self.mono_executable = settings.orbslam_executable
            logger.info(f"ORB-SLAM3 Configuration ({settings.environment}):")
            logger.info(f"   Base path: {self.orbslam_path}")
            self.s3_client = boto3.client('s3', aws_access_key_id=settings.aws_access_key_id, aws_secret_access_key=settings.aws_secret_access_key, region_name=settings.aws_region)
            self._validate_paths()
        else:
            logger.info(f"ORB-SLAM3 not available on {settings.environment}")
            self.orbslam_path = None; self.s3_client = None
        
    def _validate_paths(self):
        paths_to_check = {"ORB-SLAM3 base": self.orbslam_path, "Vocabulary": self.vocabulary_path, "Config": self.config_path, "Executable": self.mono_executable}
        if not all(p and os.path.exists(p) for p in paths_to_check.values()):
            logger.error(f"ORB-SLAM3 setup incomplete on {settings.environment}")
    
    async def process_video(self, front_lens_video: Dict, capture_id: int) -> Optional[Dict]:
        if not settings.orbslam_available:
            return {"status": "skipped", "reason": f"ORB-SLAM3 not available on {settings.environment}"}
        
        logger.info(f"Starting ORB-SLAM3 mono_euroc processing for capture {capture_id}")
        await slam_progress_monitor.update_capture_progress(capture_id, {'progress': 0, 'stage': 'initialization'})
        
        try:
            video_path = await self._download_video_to_server(front_lens_video['s3_url'], capture_id)
            if not video_path: return None
            
            euroc_dataset_path = await self._create_euroc_dataset(video_path, capture_id)
            if not euroc_dataset_path: return None
            
            success = await self._run_orbslam_mono_euroc(euroc_dataset_path, capture_id)
            if not success: return None
            
            trajectory = await self._extract_trajectory_data(capture_id)
            if not trajectory: return None
            
            project_id = front_lens_video.get('project_id')
            s3_upload_result = await self._upload_trajectory_to_s3(capture_id, project_id)
            if s3_upload_result: trajectory['s3_files'] = s3_upload_result
            
            await self._cleanup_files(video_path, euroc_dataset_path, capture_id)
            await slam_progress_monitor.update_capture_progress(capture_id, {'progress': 100, 'stage': 'complete'})
            
            logger.info(f"ORB-SLAM3 PROCESSING COMPLETED for capture {capture_id}")
            return trajectory
        except Exception as e:
            logger.error(f"ORB-SLAM3 CRITICAL ERROR for capture {capture_id}: {str(e)}")
            await slam_progress_monitor.update_capture_progress(capture_id, {'progress': 0, 'stage': 'failed', 'message': str(e)})
            return None
    
    async def _create_euroc_dataset(self, video_path: str, capture_id: int) -> Optional[str]:
        """
        FIXED: Creates a proper EuRoC format dataset, including the critical step of
        renaming image files to match their timestamps.
        """
        try:
            dataset_dir = f"{self.orbslam_path}/capture_{capture_id}_euroc"
            cam0_dir = f"{dataset_dir}/mav0/cam0"
            data_dir = f"{cam0_dir}/data"
            
            if os.path.exists(dataset_dir): shutil.rmtree(dataset_dir)
            os.makedirs(data_dir, exist_ok=True)
            
            logger.info(f"STEP 2.1: Extracting frames from video...")
            
            # --- CRITICAL FIX 1: Resolution MUST match the YAML file ---
            frames_cmd = [
                "ffmpeg", "-y", "-i", video_path,
                "-vf", "scale=1024:1024,format=gray",  # Match Insta360_X3.yaml (1024x1024)
                "-q:v", "2",
                f"{data_dir}/%010d.png" # Create sequential files first
            ]
            
            result = subprocess.run(frames_cmd, capture_output=True, text=True, timeout=1800)
            if result.returncode != 0:
                logger.error(f"Frame extraction failed: {result.stderr}"); return None
            
            frame_files = sorted([f for f in os.listdir(data_dir) if f.endswith('.png')])
            if not frame_files:
                logger.error(f"No frames were extracted from video"); return None
            
            logger.info(f"STEP 2.2: Generating timestamps file...")
            timestamps_file = f"{cam0_dir}/times.txt"
            
            # Get FPS for accurate timestamp calculation
            fps_result = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=r_frame_rate", "-of", "default=noprint_wrappers=1:nokey=1", video_path], capture_output=True, text=True)
            fps_str = fps_result.stdout.strip()
            fps = eval(fps_str) if fps_result.returncode == 0 and fps_str and '/' in fps_str else (float(fps_str) if fps_str else 30.0)

            # Use a deterministic, large base timestamp to ensure validity
            base_timestamp = 1000000000000000000 
            with open(timestamps_file, 'w') as f:
                for i in range(len(frame_files)):
                    timestamp_ns = base_timestamp + int(i * (1e9 / fps))
                    f.write(f"{timestamp_ns}\n")
            
            logger.info(f"STEP 2.3: Renaming {len(frame_files)} frames to match timestamps...")
            with open(timestamps_file, 'r') as f:
                timestamps = [line.strip() for line in f.readlines()]
            
            if len(frame_files) != len(timestamps):
                logger.error(f"CRITICAL MISMATCH: {len(frame_files)} frames vs {len(timestamps)} timestamps."); return None

            for i, frame_file in enumerate(frame_files):
                src_path = os.path.join(data_dir, frame_file)
                dst_path = os.path.join(data_dir, f"{timestamps[i]}.png")
                os.rename(src_path, dst_path)
            
            logger.info("STEP 2.3 SUCCESS: All frames renamed.")

            if self._verify_euroc_structure(dataset_dir):
                return dataset_dir
            else:
                logger.error("EuRoC structure verification failed"); return None
            
        except Exception as e:
            logger.error(f"EuRoC dataset creation failed: {str(e)}"); return None

    def _verify_euroc_structure(self, dataset_dir: str) -> bool:
        required_paths = [f"{dataset_dir}/mav0/cam0/data", f"{dataset_dir}/mav0/cam0/times.txt"]
        for path in required_paths:
            if not os.path.exists(path): logger.error(f"Missing required EuRoC path: {path}"); return False
        
        frames = [f for f in os.listdir(f"{dataset_dir}/mav0/cam0/data") if f.endswith('.png')]
        with open(f"{dataset_dir}/mav0/cam0/times.txt", 'r') as f:
            timestamp_lines = f.readlines()
        
        if not frames: logger.error(f"No frames found"); return False
        if len(frames) != len(timestamp_lines): logger.error(f"Mismatch: {len(frames)} frames vs {len(timestamp_lines)} timestamps"); return False

        # Verify the first filename matches the first timestamp
        first_frame_name = sorted(frames)[0].replace('.png', '')
        first_timestamp = timestamp_lines[0].strip()
        if first_frame_name != first_timestamp:
            logger.error(f"CRITICAL FILENAME MISMATCH! Frame: '{first_frame_name}', Timestamp: '{first_timestamp}'"); return False
        
        logger.info(f"✅ EuRoC structure verified: {len(frames)} frames with matching, timestamped filenames.")
        return True
    
    async def _run_orbslam_mono_euroc(self, euroc_dataset_path: str, capture_id: int) -> bool:
        try:
            if not self._verify_euroc_structure(euroc_dataset_path): return False
            
            data_dir = f"{euroc_dataset_path}/mav0/cam0/data"
            frame_count = len([f for f in os.listdir(data_dir) if f.endswith('.png')])
            
            timestamps_file = f"{euroc_dataset_path}/mav0/cam0/times.txt"
            cmd = [self.mono_executable, self.vocabulary_path, self.config_path, euroc_dataset_path, timestamps_file]
            
            # --- CRITICAL FIX: Set headless environment variables ---
            env = os.environ.copy()
            env['PANGOLIN_WINDOW_URI'] = 'headless://'
            
            logger.info(f"Starting ORB-SLAM3 mono_euroc with {frame_count} frames in headless mode...")
            
            process = subprocess.Popen(cmd, cwd=self.orbslam_path, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, env=env, bufsize=1, universal_newlines=True)
            
            while True:
                if process.poll() is not None: break
                line = process.stdout.readline()
                if line:
                    logger.info(f"ORB-SLAM3: {line.strip()}")
                    progress_info = slam_progress_monitor.extract_progress_from_output(line)
                    if progress_info: await slam_progress_monitor.update_capture_progress(capture_id, progress_info)
                else: break
            
            return_code = process.poll()
            
            # CRITICAL FIX: Check for trajectory files with proper success conditions
            trajectory_files = [
                f"{self.orbslam_path}/KeyFrameTrajectory.txt",
                f"{self.orbslam_path}/CameraTrajectory.txt"
            ]
            
            keyframe_exists = os.path.exists(trajectory_files[0])
            camera_exists = os.path.exists(trajectory_files[1]) 
            
            # SUCCESS if either return_code is 0 OR None (normal completion) AND trajectory files exist
            if (return_code is None or return_code == 0) and (keyframe_exists or camera_exists):
                # Move trajectory files to capture-specific names to avoid conflicts
                timestamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
                
                if keyframe_exists:
                    new_keyframe_path = f"{self.orbslam_path}/KeyFrameTrajectory_capture_{capture_id}_{timestamp}.txt"
                    shutil.move(trajectory_files[0], new_keyframe_path)
                    logger.info(f"Keyframe trajectory renamed to: {new_keyframe_path}")
                
                if camera_exists:
                    new_camera_path = f"{self.orbslam_path}/CameraTrajectory_capture_{capture_id}_{timestamp}.txt"
                    shutil.move(trajectory_files[1], new_camera_path)
                    logger.info(f"Camera trajectory renamed to: {new_camera_path}")
                
                logger.info(f"ORB-SLAM3 completed successfully.")
                return True
            else:
                logger.error(f"ORB-SLAM3 failed with return code: {return_code}. Keyframe file found: {keyframe_exists}")
                return False
                
        except Exception as e:
            logger.error(f"ORB-SLAM3 execution failed: {str(e)}"); return False

    async def _download_video_to_server(self, s3_url: str, capture_id: int) -> Optional[str]:
        try:
            video_dir = f"{self.orbslam_path}/capture_{capture_id}_video"
            os.makedirs(video_dir, exist_ok=True)
            video_path = f"{video_dir}/input_video.mp4"
            
            # Add INSV to MP4 conversion if needed
            if s3_url.endswith('.insv'):
                # Download INSV file first
                insv_path = f"{video_dir}/input_video.insv"
                with requests.get(s3_url, stream=True) as r:
                    r.raise_for_status()
                    with open(insv_path, 'wb') as f:
                        for chunk in r.iter_content(chunk_size=8192): f.write(chunk)
                
                # Convert INSV to MP4 using the conversion script
                convert_script = f"{self.orbslam_path}/convert_insta360.sh"
                if os.path.exists(convert_script):
                    result = subprocess.run([convert_script, insv_path, video_path], capture_output=True, text=True, timeout=600)
                    if result.returncode != 0:
                        logger.error(f"INSV conversion failed: {result.stderr}")
                        return None
                    os.remove(insv_path)  # Clean up original INSV
                else:
                    logger.error(f"INSV conversion script not found: {convert_script}")
                    return None
            else:
                # Direct MP4 download
                with requests.get(s3_url, stream=True) as r:
                    r.raise_for_status()
                    with open(video_path, 'wb') as f:
                        for chunk in r.iter_content(chunk_size=8192): f.write(chunk)
            
            return video_path
        except Exception as e:
            logger.error(f"Download failed: {str(e)}"); return None

    async def _upload_trajectory_to_s3(self, capture_id: int, project_id: int) -> Optional[Dict]:
        try:
            s3_prefix = f"{settings.s3_prefix}{project_id}/captures/{capture_id}/trajectories/"
            timestamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
            uploaded_files = {}
            
            import glob
            keyframe_files = glob.glob(f"{self.orbslam_path}/KeyFrameTrajectory_capture_{capture_id}_*.txt")
            camera_files = glob.glob(f"{self.orbslam_path}/CameraTrajectory_capture_{capture_id}_*.txt")
            
            if keyframe_files:
                local_path = keyframe_files[0]
                s3_key = f"{s3_prefix}keyframe_trajectory_{timestamp}.txt"
                # FIXED: Remove ACL parameter
                self.s3_client.upload_file(local_path, settings.s3_bucket_name, s3_key)
                uploaded_files['keyframe_trajectory'] = {
                    's3_key': s3_key, 
                    's3_url': f"https://{settings.s3_bucket_name}.s3.amazonaws.com/{s3_key}"
                }
                os.remove(local_path)
            
            if camera_files:
                local_path = camera_files[0]
                s3_key = f"{s3_prefix}camera_trajectory_{timestamp}.txt"
                # FIXED: Remove ACL parameter
                self.s3_client.upload_file(local_path, settings.s3_bucket_name, s3_key)
                uploaded_files['camera_trajectory'] = {
                    's3_key': s3_key, 
                    's3_url': f"https://{settings.s3_bucket_name}.s3.amazonaws.com/{s3_key}"
                }
                os.remove(local_path)
            
            # JSON upload fix
            json_trajectory = await self._create_json_trajectory(capture_id, keyframe_files[0] if keyframe_files else None)
            if json_trajectory:
                with tempfile.NamedTemporaryFile(mode='w', delete=False, suffix=".json") as tmp:
                    json.dump(json_trajectory, tmp, indent=2)
                    tmp_path = tmp.name
                json_s3_key = f"{s3_prefix}trajectory_summary_{timestamp}.json"
                # FIXED: Remove ACL parameter
                self.s3_client.upload_file(tmp_path, settings.s3_bucket_name, json_s3_key)
                uploaded_files['trajectory_json'] = {
                    's3_key': json_s3_key, 
                    's3_url': f"https://{settings.s3_bucket_name}.s3.amazonaws.com/{json_s3_key}"
                }
                os.unlink(tmp_path)
            
            return uploaded_files
        except Exception as e:
            logger.error(f"S3 trajectory upload failed: {str(e)}")
            return None

    async def _create_json_trajectory(self, capture_id: int, trajectory_file_path: Optional[str] = None) -> Optional[Dict]:
        if trajectory_file_path:
            return await self._extract_trajectory_data_from_file(capture_id, trajectory_file_path)
        else:
            return await self._extract_trajectory_data(capture_id)

    async def _extract_trajectory_data_from_file(self, capture_id: int, trajectory_file: str) -> Optional[Dict]:
        try:
            if not os.path.exists(trajectory_file): return None
            points = []
            with open(trajectory_file, 'r') as f:
                for line in f:
                    parts = line.strip().split()
                    if len(parts) >= 8:
                        points.append({
                            "timestamp": float(parts[0]), 
                            "x": float(parts[1]), 
                            "y": float(parts[2]), 
                            "z": float(parts[3]), 
                            "qx": float(parts[4]), 
                            "qy": float(parts[5]), 
                            "qz": float(parts[6]), 
                            "qw": float(parts[7])
                        })
            return {
                "capture_id": capture_id,
                "keyframe_trajectory": points,
                "processing_info": {
                    "processed_at": datetime.now(timezone.utc).isoformat(),
                    "environment": settings.environment,
                    "total_keyframes": len(points)
                }
            } if points else None
        except Exception as e:
            logger.error(f"Trajectory extraction failed: {str(e)}"); return None

    async def _extract_trajectory_data(self, capture_id: int) -> Optional[Dict]:
        # Look for capture-specific files first
        import glob
        pattern = f"{self.orbslam_path}/KeyFrameTrajectory_capture_{capture_id}_*.txt"
        files = glob.glob(pattern)
        
        if files:
            return await self._extract_trajectory_data_from_file(capture_id, files[0])
        else:
            # Fallback to standard filename
            trajectory_file = f"{self.orbslam_path}/KeyFrameTrajectory.txt"
            return await self._extract_trajectory_data_from_file(capture_id, trajectory_file)

    async def _cleanup_files(self, video_path: str, euroc_dataset_path: str, capture_id: int):
        if video_path and os.path.exists(os.path.dirname(video_path)): shutil.rmtree(os.path.dirname(video_path))
        if euroc_dataset_path and os.path.exists(euroc_dataset_path): shutil.rmtree(euroc_dataset_path)
        
        # Clean up any remaining capture-specific trajectory files
        import glob
        for pattern in [f"*trajectory*capture_{capture_id}_*.txt"]:
            for file_path in glob.glob(os.path.join(self.orbslam_path, pattern)):
                try:
                    os.remove(file_path)
                    logger.info(f"Cleaned up trajectory file: {file_path}")
                except:
                    pass

orbslam_processor = ORBSLAMProcessor()