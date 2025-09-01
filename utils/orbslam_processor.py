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
            
            # Look for capture-specific trajectory files
            keyframe_pattern = f"{self.orbslam_path}/KeyFrameTrajectory_capture_{capture_id}_*.txt"
            camera_pattern = f"{self.orbslam_path}/CameraTrajectory_capture_{capture_id}_*.txt"
            
            import glob
            keyframe_files = glob.glob(keyframe_pattern)
            camera_files = glob.glob(camera_pattern)
            
            if keyframe_files:
                local_path = keyframe_files[0]  # Get the most recent one
                s3_key = f"{s3_prefix}keyframe_trajectory_{timestamp}.txt"
                self.s3_client.upload_file(local_path, settings.s3_bucket_name, s3_key, ExtraArgs={'ACL': 'public-read'})
                uploaded_files['keyframe_trajectory'] = {'s3_key': s3_key, 's3_url': f"https://{settings.s3_bucket_name}.s3.amazonaws.com/{s3_key}"}
                # Clean up local file
                os.remove(local_path)
            
            if camera_files:
                local_path = camera_files[0]
                s3_key = f"{s3_prefix}camera_trajectory_{timestamp}.txt"
                self.s3_client.upload_file(local_path, settings.s3_bucket_name, s3_key, ExtraArgs={'ACL': 'public-read'})
                uploaded_files['camera_trajectory'] = {'s3_key': s3_key, 's3_url': f"https://{settings.s3_bucket_name}.s3.amazonaws.com/{s3_key}"}
                os.remove(local_path)
            
            # Create and upload JSON summary
            json_trajectory = await self._create_json_trajectory(capture_id, keyframe_files[0] if keyframe_files else None)
            if json_trajectory:
                with tempfile.NamedTemporaryFile(mode='w', delete=False, suffix=".json") as tmp:
                    json.dump(json_trajectory, tmp, indent=2); tmp_path = tmp.name
                json_s3_key = f"{s3_prefix}trajectory_summary_{timestamp}.json"
                self.s3_client.upload_file(tmp_path, settings.s3_bucket_name, json_s3_key, ExtraArgs={'ACL': 'public-read', 'ContentType': 'application/json'})
                uploaded_files['trajectory_json'] = {'s3_key': json_s3_key, 's3_url': f"https://{settings.s3_bucket_name}.s3.amazonaws.com/{json_s3_key}"}
                os.unlink(tmp_path)
            
            return uploaded_files
        except Exception as e:
            logger.error(f"S3 trajectory upload failed: {str(e)}"); return None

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


# import asyncio
# import os
# import json
# import re
# import subprocess
# import tempfile
# import time
# import requests
# import shutil
# import boto3
# from botocore.exceptions import ClientError
# import uuid
# from datetime import datetime, timezone
# from typing import Dict, Any, Optional
# from utils.logger import logger
# from settings import settings


# # class SLAMProgressMonitor:
# #     """Progress monitor for ORB-SLAM3 processing with real-time updates."""
    
# #     def __init__(self):
# #         self.progress_patterns = [
# #             # ORB-SLAM3 specific progress patterns
# #             r'Frame\s*(\d+)\s*/\s*(\d+)',                    # Frame 150/300
# #             r'Processing frame:\s*(\d+)\s*of\s*(\d+)',       # Processing frame: 150 of 300
# #             r'Processed\s*(\d+)\s*frames',                   # Processed 150 frames
# #             r'KeyFrame\s*(\d+)\s*created',                   # KeyFrame 25 created
# #             r'Map points:\s*(\d+)',                          # Map points: 1500
# #             r'Tracking.*?(\d+)%',                            # Tracking progress: 45%
# #             r'Bundle Adjustment.*?(\d+)%',                   # Bundle Adjustment: 67%
# #             r'Loop Closure.*?(\d+)%',                        # Loop Closure: 89%
# #         ]
        
# #         # Stage weights for overall progress calculation
# #         self.stage_weights = {
# #             'initialization': 10,     # 0-10%
# #             'tracking': 60,          # 10-70%  
# #             'mapping': 20,           # 70-90%
# #             'optimization': 10       # 90-100%
# #         }
        
# #         self.current_stage = 'initialization'
# #         self.stage_progress = 0
# #         self.total_frames = 0
# #         self.processed_frames = 0
# #         self.keyframes_created = 0
    
# #     def extract_progress_from_output(self, output_line: str) -> Optional[Dict[str, Any]]:
# #         """Extract progress information from ORB-SLAM3 output."""
# #         output_lower = output_line.lower().strip()
        
# #         # Detect stage changes
# #         if 'system ready' in output_lower or 'slam initialized' in output_lower:
# #             self.current_stage = 'tracking'
# #             return {'stage': 'tracking', 'message': 'SLAM system initialized, starting tracking'}
        
# #         elif 'bundle adjustment' in output_lower:
# #             self.current_stage = 'mapping'
# #             return {'stage': 'mapping', 'message': 'Bundle adjustment in progress'}
        
# #         elif 'loop closure' in output_lower or 'global ba' in output_lower:
# #             self.current_stage = 'optimization'
# #             return {'stage': 'optimization', 'message': 'Loop closure and optimization'}
        
# #         elif 'trajectory saved' in output_lower or 'saving trajectory' in output_lower:
# #             return {'stage': 'complete', 'progress': 100, 'message': 'Trajectory generation complete'}
        
# #         # Extract numeric progress
# #         for pattern in self.progress_patterns:
# #             match = re.search(pattern, output_lower, re.IGNORECASE)
# #             if match:
# #                 if len(match.groups()) == 2:  # Frame X/Y format
# #                     current = int(match.group(1))
# #                     total = int(match.group(2))
# #                     if total > 0:
# #                         self.processed_frames = current
# #                         self.total_frames = total
# #                         frame_progress = (current / total) * 100
                        
# #                         # Map frame progress to current stage
# #                         overall_progress = self._calculate_overall_progress(frame_progress)
                        
# #                         return {
# #                             'stage': self.current_stage,
# #                             'progress': min(overall_progress, 99),  # Never report 100% until truly complete
# #                             'frames_processed': current,
# #                             'total_frames': total,
# #                             'message': f'Processing frame {current}/{total}'
# #                         }
                
# #                 elif len(match.groups()) == 1:  # Single number format
# #                     value = int(match.group(1))
                    
# #                     if 'keyframe' in output_lower:
# #                         self.keyframes_created = value
# #                         keyframe_progress = min((value / 50) * 100, 95)  # Assume ~50 keyframes max
# #                         overall_progress = self._calculate_overall_progress(keyframe_progress)
                        
# #                         return {
# #                             'stage': self.current_stage,
# #                             'progress': min(overall_progress, 99),
# #                             'keyframes': value,
# #                             'message': f'{value} keyframes created'
# #                         }
        
# #         return None
    
# #     def _calculate_overall_progress(self, stage_progress: float) -> int:
# #         """Calculate overall progress based on current stage and stage progress."""
# #         stage_start_percent = {
# #             'initialization': 0,
# #             'tracking': 10,
# #             'mapping': 70,
# #             'optimization': 90
# #         }
        
# #         start_percent = stage_start_percent.get(self.current_stage, 0)
# #         stage_weight = self.stage_weights.get(self.current_stage, 10)
        
# #         # Calculate progress within current stage
# #         progress_in_stage = (stage_progress / 100) * stage_weight
# #         overall_progress = start_percent + progress_in_stage
        
# #         return min(int(overall_progress), 99)
    
# #     async def update_capture_progress(self, capture_id: int, progress_info: Dict[str, Any]):
# #         """Update capture progress in database."""
# #         db = None
# #         try:
# #             from database import get_db
# #             from tables import Capture
            
# #             db = next(get_db())
# #             capture = db.query(Capture).filter(Capture.id == capture_id).first()
# #             if capture:
# #                 # Update ORB-SLAM specific fields
# #                 if hasattr(capture, 'orbslam_progress'):
# #                     old_progress = capture.orbslam_progress or 0
# #                     capture.orbslam_progress = progress_info.get('progress', 0)
# #                 else:
# #                     # Add progress field if it doesn't exist
# #                     old_progress = 0
                
# #                 capture.orbslam_keyframes = progress_info.get('keyframes', capture.orbslam_keyframes or 0)
                
# #                 # Update processing stage information
# #                 if hasattr(capture, 'orbslam_stage'):
# #                     capture.orbslam_stage = progress_info.get('stage', 'processing')
                
# #                 db.commit()
# #                 logger.info(f"SLAM PROGRESS UPDATE: Capture {capture_id} = {old_progress}% → {progress_info.get('progress', 0)}% [{progress_info.get('stage', 'unknown')}]")
                
# #         except Exception as e:
# #             logger.error(f"SLAM PROGRESS UPDATE FAILED: Capture {capture_id} - {str(e)}")
# #         finally:
# #             if db:
# #                 db.close()


# # # Initialize global SLAM progress monitor
# # slam_progress_monitor = SLAMProgressMonitor()


# # class ORBSLAMProcessor:
# #     """Enhanced ORB-SLAM3 processor with corrected paths and video processing."""
    
# #     def __init__(self):
# #         # Use settings to determine ORB-SLAM3 availability
# #         if settings.orbslam_available:
# #             # ORB-SLAM3 is available (Ubuntu server)
# #             self.orbslam_path = settings.orbslam_base_path
# #             self.vocabulary_path = settings.orbslam_vocabulary
# #             self.config_path = settings.orbslam_config
# #             self.mono_executable = settings.orbslam_executable
# #             self.convert_script = settings.orbslam_convert_script
            
# #             logger.info(f"ORB-SLAM3 Configuration ({settings.environment}):")
# #             logger.info(f"   Base path: {self.orbslam_path}")
# #             logger.info(f"   Vocabulary: {self.vocabulary_path}")
# #             logger.info(f"   Config: {self.config_path}")
# #             logger.info(f"   Executable: {self.mono_executable}")
            
# #             # Initialize S3 client
# #             self.s3_client = boto3.client(
# #                 's3',
# #                 aws_access_key_id=settings.aws_access_key_id,
# #                 aws_secret_access_key=settings.aws_secret_access_key,
# #                 region_name=settings.aws_region
# #             )
            
# #             # Validate paths only if ORB-SLAM3 is supposed to be available
# #             self._validate_paths()
# #         else:
# #             # ORB-SLAM3 not available (local development)
# #             logger.info(f"ORB-SLAM3 not available on {settings.environment}")
# #             logger.info(f"ORB-SLAM3 processing will be gracefully disabled")
# #             self.orbslam_path = None
# #             self.s3_client = None
        
# #     def _validate_paths(self):
# #         """Validate that all required paths exist and suggest alternatives."""
# #         paths_to_check = {
# #             "ORB-SLAM3 base": self.orbslam_path,
# #             "Vocabulary": self.vocabulary_path,
# #             "Config": self.config_path,
# #             "Executable": self.mono_executable
# #         }
        
# #         all_valid = True
# #         for name, path in paths_to_check.items():
# #             if path and os.path.exists(path):
# #                 logger.info(f"✅ {name} found: {path}")
# #             else:
# #                 logger.error(f"❌ {name} NOT found: {path}")
                
# #                 # Suggest alternatives for missing config file
# #                 if name == "Config" and self.orbslam_path:
# #                     possible_configs = [
# #                         f"{self.orbslam_path}/Examples/Monocular/EuRoC.yaml",
# #                         f"{self.orbslam_path}/Examples/Monocular/TUM1.yaml",
# #                         f"{self.orbslam_path}/Examples/Monocular/TUM2.yaml",
# #                         f"{self.orbslam_path}/Examples/Monocular/TUM3.yaml"
# #                     ]
                    
# #                     for alt_config in possible_configs:
# #                         if os.path.exists(alt_config):
# #                             logger.info(f"🔍 Alternative config found: {alt_config}")
# #                             # Update the config path to use existing file
# #                             self.config_path = alt_config
# #                             settings.orbslam_config = alt_config
# #                             logger.info(f"🔄 Updated config path to: {alt_config}")
# #                             break
# #                     else:
# #                         logger.error("❌ No alternative config files found")
# #                         all_valid = False
# #                 else:
# #                     all_valid = False
        
# #         if not all_valid:
# #             logger.error(f"ORB-SLAM3 setup incomplete on {settings.environment}")
# #         else:
# #             logger.info("✅ All ORB-SLAM3 paths validated successfully")
    
# #     async def process_video(self, front_lens_video: Dict, capture_id: int) -> Optional[Dict]:
# #         """Process front lens video with ORB-SLAM3 mono_euroc executable."""
        
# #         # Check if ORB-SLAM3 is available before processing
# #         if not settings.orbslam_available:
# #             logger.info(f"ORB-SLAM3 not available on {settings.environment}")
# #             logger.info(f"Skipping ORB-SLAM3 processing for capture {capture_id}")
# #             logger.info(f"Video: {front_lens_video.get('file_name', 'unknown')} - uploaded successfully but not processed")
            
# #             return {
# #                 "status": "skipped",
# #                 "reason": f"ORB-SLAM3 not available on {settings.environment}",
# #                 "environment": settings.environment,
# #                 "capture_id": capture_id,
# #                 "video_info": {
# #                     "file_name": front_lens_video.get('file_name', 'unknown'),
# #                     "s3_url": front_lens_video.get('s3_url', ''),
# #                     "processed_at": datetime.now(timezone.utc).isoformat()
# #                 }
# #             }
        
# #         # ORB-SLAM3 is available, proceed with processing
# #         logger.info(f"Starting ORB-SLAM3 mono_euroc processing for capture {capture_id}")
# #         logger.info(f"Video: {front_lens_video.get('file_name', 'unknown')}")
# #         logger.info(f"Environment: {settings.environment}")
        
# #         # Initialize progress tracking
# #         await slam_progress_monitor.update_capture_progress(capture_id, {
# #             'progress': 0,
# #             'stage': 'initialization',
# #             'message': 'Starting ORB-SLAM3 processing'
# #         })
        
# #         try:
# #             # Step 1: Download video from S3 to server
# #             logger.info(f"STEP 1: Downloading video from S3...")
# #             await slam_progress_monitor.update_capture_progress(capture_id, {
# #                 'progress': 5,
# #                 'stage': 'initialization',
# #                 'message': 'Downloading video from S3'
# #             })
            
# #             video_path = await self._download_video_to_server(front_lens_video['s3_url'], capture_id)
# #             if not video_path:
# #                 logger.error(f"STEP 1 FAILED: Could not download video")
# #                 return None
# #             logger.info(f"STEP 1 SUCCESS: Video saved to {video_path}")
            
# #             # Step 2: Extract frames and create EuRoC format dataset
# #             logger.info(f"STEP 2: Converting video to EuRoC format for mono_euroc...")
# #             await slam_progress_monitor.update_capture_progress(capture_id, {
# #                 'progress': 15,
# #                 'stage': 'initialization',
# #                 'message': 'Converting video to EuRoC format'
# #             })
            
# #             euroc_dataset_path = await self._create_euroc_dataset(video_path, capture_id)
# #             if not euroc_dataset_path:
# #                 logger.error(f"STEP 2 FAILED: Could not create EuRoC dataset")
# #                 return None
# #             logger.info(f"STEP 2 SUCCESS: EuRoC dataset ready at {euroc_dataset_path}")
            
# #             # Step 3: Run ORB-SLAM3 mono_euroc with retry logic
# #             logger.info(f"STEP 3: Running ORB-SLAM3 mono_euroc with progress tracking...")
# #             await slam_progress_monitor.update_capture_progress(capture_id, {
# #                 'progress': 20,
# #                 'stage': 'tracking',
# #                 'message': 'Starting ORB-SLAM3 mono_euroc processing'
# #             })
            
# #             # Retry logic for ORB-SLAM3 processing
# #             max_retries = settings.orbslam_max_retries
# #             retry_count = 0
# #             success = False
            
# #             while retry_count <= max_retries and not success:
# #                 if retry_count > 0:
# #                     logger.warning(f"ORB-SLAM3 retry attempt {retry_count}/{max_retries}")
# #                     await slam_progress_monitor.update_capture_progress(capture_id, {
# #                         'progress': 20,
# #                         'stage': 'tracking',
# #                         'message': f'Retrying ORB-SLAM3 processing (attempt {retry_count + 1})'
# #                     })
                    
# #                     # Clean up any partial results from previous attempt
# #                     await self._cleanup_partial_results(capture_id)
                
# #                 success = await self._run_orbslam_mono_euroc(euroc_dataset_path, capture_id)
                
# #                 if not success:
# #                     retry_count += 1
# #                     if retry_count <= max_retries:
# #                         logger.warning(f"ORB-SLAM3 attempt {retry_count} failed, will retry...")
# #                         await asyncio.sleep(30)  # Wait 30 seconds before retry
# #                     else:
# #                         logger.error(f"STEP 3 FAILED: ORB-SLAM3 processing failed after {max_retries + 1} attempts")
# #                         return None
            
# #             logger.info(f"STEP 3 SUCCESS: ORB-SLAM3 completed after {retry_count + 1} attempts")
            
# #             # Step 4: Extract trajectory data
# #             logger.info(f"STEP 4: Extracting trajectory data...")
# #             await slam_progress_monitor.update_capture_progress(capture_id, {
# #                 'progress': 95,
# #                 'stage': 'optimization',
# #                 'message': 'Extracting trajectory data'
# #             })
            
# #             trajectory = await self._extract_trajectory_data(capture_id)
# #             if not trajectory:
# #                 logger.error(f"STEP 4 FAILED: Could not extract trajectory")
# #                 return None
# #             logger.info(f"STEP 4 SUCCESS: Trajectory extracted")
            
# #             # Step 4.5: Upload trajectory files to S3
# #             logger.info(f"STEP 4.5: Uploading trajectory files to S3...")
# #             await slam_progress_monitor.update_capture_progress(capture_id, {
# #                 'progress': 98,
# #                 'stage': 'optimization',
# #                 'message': 'Uploading trajectory files to S3'
# #             })
            
# #             project_id = front_lens_video.get('project_id')
# #             s3_upload_result = await self._upload_trajectory_to_s3(capture_id, project_id)
# #             if s3_upload_result:
# #                 trajectory['s3_files'] = s3_upload_result
# #                 logger.info(f"STEP 4.5 SUCCESS: Trajectory files uploaded to S3")
# #             else:
# #                 logger.warning(f"STEP 4.5 WARNING: S3 upload failed, continuing with processing")
            
# #             # Step 5: Cleanup
# #             logger.info(f"STEP 5: Cleaning up...")
# #             await self._cleanup_files(video_path, euroc_dataset_path, capture_id)
# #             logger.info(f"STEP 5 SUCCESS: Cleanup completed")
            
# #             # Final progress update
# #             await slam_progress_monitor.update_capture_progress(capture_id, {
# #                 'progress': 100,
# #                 'stage': 'complete',
# #                 'message': 'ORB-SLAM3 processing completed successfully'
# #             })
            
# #             logger.info(f"ORB-SLAM3 PROCESSING COMPLETED for capture {capture_id}")
# #             return trajectory
            
# #         except Exception as e:
# #             logger.error(f"ORB-SLAM3 CRITICAL ERROR for capture {capture_id}: {str(e)}")
            
# #             # Update progress with error
# #             await slam_progress_monitor.update_capture_progress(capture_id, {
# #                 'progress': 0,
# #                 'stage': 'failed',
# #                 'message': f'Processing failed: {str(e)}'
# #             })
            
# #             return None
    
# #     async def _create_euroc_dataset(self, video_path: str, capture_id: int) -> Optional[str]:
# #         """FIXED: Create proper EuRoC format dataset from video for mono_euroc executable."""
# #         try:
# #             # Create base dataset directory
# #             dataset_dir = f"{self.orbslam_path}/capture_{capture_id}_euroc"
# #             cam0_dir = f"{dataset_dir}/mav0/cam0"
# #             data_dir = f"{cam0_dir}/data"
            
# #             # Clean up any existing directory first
# #             if os.path.exists(dataset_dir):
# #                 shutil.rmtree(dataset_dir)
            
# #             # Create the EuRoC directory structure
# #             os.makedirs(data_dir, exist_ok=True)
            
# #             logger.info(f"Converting video to EuRoC format...")
# #             logger.info(f"Dataset directory: {dataset_dir}")
# #             logger.info(f"Frames directory: {data_dir}")
            
# #             # Get video information first
# #             fps_cmd = [
# #                 "ffprobe", "-v", "quiet", "-select_streams", "v:0",
# #                 "-show_entries", "stream=r_frame_rate", "-of", "csv=s=x:p=0", video_path
# #             ]
# #             fps_result = subprocess.run(fps_cmd, capture_output=True, text=True)
            
# #             if fps_result.returncode == 0 and fps_result.stdout.strip():
# #                 fps_str = fps_result.stdout.strip()
# #                 if '/' in fps_str:
# #                     num, den = fps_str.split('/')
# #                     fps = float(num) / float(den)
# #                 else:
# #                     fps = float(fps_str)
# #             else:
# #                 logger.warning("Could not detect video FPS, using default 30fps")
# #                 fps = 30.0
            
# #             logger.info(f"Video FPS detected: {fps:.2f}")
            
# #             # FIXED: Better frame extraction settings for ORB-SLAM3
# #             # Use consistent 1024x1024 resolution that matches config file
# #             frames_cmd = [
# #                     "ffmpeg", "-y", "-i", video_path,
# #                     "-vf", "scale=752:480,format=rgb24",  # Match Insta360 X3 resolution
# #                     "-q:v", "1",  # Highest quality
# #                     "-r", str(min(fps, 30)),  # Cap at 30fps for SLAM
# #                     f"{data_dir}/%010d.png"
# #                 ]
            
# #             logger.info(f"Extracting frames with command: {' '.join(frames_cmd)}")
            
# #             result = subprocess.run(frames_cmd, capture_output=True, text=True, timeout=1800)  # 30 min timeout
# #             if result.returncode != 0:
# #                 logger.error(f"Frame extraction failed: {result.stderr}")
# #                 logger.error(f"FFmpeg stdout: {result.stdout}")
# #                 return None
            
# #             # Verify frames were created
# #             frame_files = sorted([f for f in os.listdir(data_dir) if f.endswith('.png')])
# #             if len(frame_files) == 0:
# #                 logger.error(f"No frames were extracted from video")
# #                 return None
            
# #             logger.info(f"Successfully extracted {len(frame_files)} frames")
            
# #             # FIXED: Create proper EuRoC timestamps (nanoseconds since epoch)
# #             timestamps_file = f"{cam0_dir}/times.txt"
            
# #             # CRITICAL FIX: Start with a realistic timestamp (current time in nanoseconds)
# #             start_timestamp_ns = int(time.time() * 1e9)  # This creates unrealistic timestamps

# #             # CORRECT FIX:
# #             with open(timestamps_file, 'w') as f:
# #                 # Use sequential timestamps starting from a realistic base
# #                 base_timestamp = 1000000000000000000  # Start from a valid epoch nanosecond
# #                 for i, frame_file in enumerate(frame_files):
# #                     timestamp_ns = base_timestamp + int(i * (1e9 / fps))
# #                     f.write(f"{timestamp_ns}\n")
            
# #             logger.info(f"Created timestamps file: {timestamps_file}")
# #             logger.info(f"First timestamp: {start_timestamp_ns}")
# #             logger.info(f"Last timestamp: {start_timestamp_ns + int((len(frame_files)-1) * (1e9 / fps))}")
# #             logger.info(f"EuRoC dataset ready with {len(frame_files)} frames at {fps:.2f}fps")
            
# #             # Verify the structure
# #             if self._verify_euroc_structure(dataset_dir):
# #                 return dataset_dir
# #             else:
# #                 logger.error("EuRoC structure verification failed")
# #                 return None
            
# #         except Exception as e:
# #             logger.error(f"EuRoC dataset creation failed: {str(e)}")
# #             return None
    
# #     def _verify_euroc_structure(self, dataset_dir: str) -> bool:
# #         """Verify EuRoC directory structure is correct."""
# #         required_paths = [
# #             f"{dataset_dir}/mav0",
# #             f"{dataset_dir}/mav0/cam0",
# #             f"{dataset_dir}/mav0/cam0/data",
# #             f"{dataset_dir}/mav0/cam0/times.txt"
# #         ]
        
# #         for path in required_paths:
# #             if not os.path.exists(path):
# #                 logger.error(f"Missing required EuRoC path: {path}")
# #                 return False
        
# #         # Check if we have frames and timestamps match
# #         data_dir = f"{dataset_dir}/mav0/cam0/data"
# #         frames = [f for f in os.listdir(data_dir) if f.endswith('.png')]
        
# #         timestamps_file = f"{dataset_dir}/mav0/cam0/times.txt"
# #         with open(timestamps_file, 'r') as f:
# #             timestamp_lines = len(f.readlines())
        
# #         if len(frames) == 0:
# #             logger.error(f"No frames found in {data_dir}")
# #             return False
        
# #         if len(frames) != timestamp_lines:
# #             logger.error(f"Mismatch: {len(frames)} frames but {timestamp_lines} timestamps")
# #             return False
        
# #         logger.info(f"✅ EuRoC structure verified: {len(frames)} frames with matching timestamps")
# #         return True
    
# #     async def _run_orbslam_mono_euroc(self, euroc_dataset_path: str, capture_id: int) -> bool:
# #         """Run ORB-SLAM3 mono_euroc executable with proper EuRoC dataset."""
# #         try:
# #             # Verify dataset structure before running
# #             if not self._verify_euroc_structure(euroc_dataset_path):
# #                 logger.error("EuRoC dataset structure invalid")
# #                 return False
            
# #             # Count frames for progress monitoring
# #             data_dir = f"{euroc_dataset_path}/mav0/cam0/data"
# #             frame_count = len([f for f in os.listdir(data_dir) if f.endswith('.png')])
# #             logger.info(f"Processing {frame_count} frames with mono_euroc")
            
# #             # Set total frames in progress monitor
# #             slam_progress_monitor.total_frames = frame_count
            
# #             # Calculate adaptive timeouts
# #             base_timeout_minutes = settings.orbslam_progress_timeout_minutes
# #             frames_per_minute = settings.orbslam_frames_per_minute_estimate
# #             estimated_minutes = max(base_timeout_minutes, frame_count / frames_per_minute)
            
# #             progress_timeout_minutes = int(estimated_minutes * 0.8)
# #             overall_timeout_minutes = int(estimated_minutes * 3)
            
# #             # Ensure minimum timeouts from settings
# #             progress_timeout_minutes = max(progress_timeout_minutes, settings.orbslam_progress_timeout_minutes)
# #             overall_timeout_minutes = max(overall_timeout_minutes, settings.orbslam_overall_timeout_minutes)
            
# #             logger.info(f"Adaptive timeouts - Progress: {progress_timeout_minutes}min, Overall: {overall_timeout_minutes}min")
            
# #             # CORRECTED: mono_euroc command format for EuRoC dataset
# #             # Command: mono_euroc vocabulary config_file dataset_path timestamps_file
# #             timestamps_file = f"{euroc_dataset_path}/mav0/cam0/times.txt"
            
# #             cmd = [
# #                 self.mono_executable,      # mono_euroc executable
# #                 self.vocabulary_path,      # ORBvoc.txt
# #                 self.config_path,         # Insta360_X3.yaml (your camera config)
# #                 euroc_dataset_path,       # Path to EuRoC dataset directory
# #                 timestamps_file           # Absolute path to timestamps file
# #             ]
            
# #             # Set up headless environment for server
# #             env = os.environ.copy()
# #             env['DISPLAY'] = ''
# #             env['PANGOLIN_WINDOW_URI'] = 'headless://'
            
# #             # Debug the exact command and environment
# #             logger.info(f"DEBUG - Full mono_euroc command: {' '.join(cmd)}")
# #             logger.info(f"DEBUG - Working directory: {self.orbslam_path}")
# #             logger.info(f"DEBUG - Dataset path: {euroc_dataset_path}")
# #             logger.info(f"DEBUG - Timestamps file: {timestamps_file}")
# #             logger.info(f"DEBUG - Config file (Insta360_X3.yaml): {self.config_path}")
# #             logger.info(f"DEBUG - Vocabulary file: {self.vocabulary_path}")
# #             logger.info(f"DEBUG - Executable: {self.mono_executable}")
            
# #             # Verify all paths exist
# #             paths_to_verify = [
# #                 ("Executable", self.mono_executable),
# #                 ("Vocabulary", self.vocabulary_path), 
# #                 ("Config", self.config_path),
# #                 ("Dataset", euroc_dataset_path),
# #                 ("Timestamps", timestamps_file)
# #             ]
            
# #             for name, path in paths_to_verify:
# #                 if os.path.exists(path):
# #                     if os.path.isfile(path):
# #                         size = os.path.getsize(path)
# #                         logger.info(f"DEBUG - {name} file exists: {path} ({size} bytes)")
# #                     else:
# #                         logger.info(f"DEBUG - {name} directory exists: {path}")
# #                 else:
# #                     logger.error(f"DEBUG - {name} NOT found: {path}")
# #                     return False
            
# #             # Test timestamps file format
# #             try:
# #                 with open(timestamps_file, 'r') as f:
# #                     first_lines = f.readlines()[:3]
# #                 logger.info(f"DEBUG - First timestamp lines: {first_lines}")
                
# #                 # ADDITIONAL DEBUG: Verify timestamp values are reasonable
# #                 first_timestamp = int(first_lines[0].strip())
# #                 if first_timestamp < 1e15:  # Should be > 1e15 for nanoseconds since epoch
# #                     logger.warning(f"DEBUG - Timestamp seems too small: {first_timestamp}")
# #                 else:
# #                     logger.info(f"DEBUG - Timestamp looks correct: {first_timestamp}")
                    
# #             except Exception as e:
# #                 logger.error(f"DEBUG - Cannot read timestamps file: {e}")
# #                 return False
            
# #             # Test a few frame files
# #             try:
# #                 data_dir = f"{euroc_dataset_path}/mav0/cam0/data"
# #                 frame_files = sorted([f for f in os.listdir(data_dir) if f.endswith('.png')])[:3]
# #                 for frame_file in frame_files:
# #                     frame_path = os.path.join(data_dir, frame_file)
# #                     frame_size = os.path.getsize(frame_path)
# #                     logger.info(f"DEBUG - Frame {frame_file}: {frame_size} bytes")
# #             except Exception as e:
# #                 logger.error(f"DEBUG - Cannot check frame files: {e}")
# #                 return False
            
# #             logger.info(f"Starting ORB-SLAM3 mono_euroc with {frame_count} frames...")
            
# #             # Start the process with real-time monitoring
# #             process = subprocess.Popen(
# #                 cmd, 
# #                 cwd=self.orbslam_path,
# #                 stdout=subprocess.PIPE,
# #                 stderr=subprocess.STDOUT,  # Combine stderr with stdout
# #                 text=True,
# #                 env=env,
# #                 bufsize=1,  # Line buffered
# #                 universal_newlines=True
# #             )
            
# #             # Monitor progress in real-time
# #             last_progress_update = time.time()
# #             last_output_time = time.time()
# #             progress_timeout_seconds = progress_timeout_minutes * 60
# #             overall_timeout_seconds = overall_timeout_minutes * 60
            
# #             total_output_lines = 0
# #             last_frame_processed = 0
            
# #             # Collect all output for debugging
# #             all_output = []
            
# #             while True:
# #                 # Check if process has finished
# #                 if process.poll() is not None:
# #                     break
                
# #                 # Read output line by line with timeout
# #                 try:
# #                     import select
# #                     ready, _, _ = select.select([process.stdout], [], [], 1.0)  # 1 second timeout
                    
# #                     if ready:
# #                         line = process.stdout.readline()
# #                         if line:
# #                             line = line.strip()
# #                             total_output_lines += 1
# #                             last_output_time = time.time()
# #                             all_output.append(line)
                            
# #                             # Log all output for debugging
# #                             logger.info(f"ORB-SLAM3 [{total_output_lines}]: {line}")
                            
# #                             # Extract progress information
# #                             progress_info = slam_progress_monitor.extract_progress_from_output(line)
# #                             if progress_info:
# #                                 await slam_progress_monitor.update_capture_progress(capture_id, progress_info)
# #                                 last_progress_update = time.time()
                                
# #                                 if 'frames_processed' in progress_info:
# #                                     current_frame = progress_info['frames_processed']
# #                                     if current_frame > last_frame_processed:
# #                                         last_frame_processed = current_frame
# #                                         logger.info(f"Progress: {current_frame}/{frame_count} frames processed")
# #                         else:
# #                             break
                    
# #                     # Enhanced timeout checks
# #                     current_time = time.time()
# #                     time_since_progress = current_time - last_progress_update
# #                     time_since_output = current_time - last_output_time
                    
# #                     # Log status every 5 minutes
# #                     if int(current_time) % 300 == 0:
# #                         logger.info(f"Status - Progress timeout: {time_since_progress/60:.1f}min, "
# #                                   f"Output timeout: {time_since_output/60:.1f}min, "
# #                                   f"Frames processed: {last_frame_processed}/{frame_count}")
                    
# #                     # Check for progress timeout
# #                     if time_since_progress > progress_timeout_seconds:
# #                         logger.error(f"ORB-SLAM3 progress timeout after {progress_timeout_minutes} minutes")
# #                         logger.error(f"Last 10 output lines: {all_output[-10:]}")
# #                         try:
# #                             process.terminate()
# #                             await asyncio.sleep(10)
# #                             if process.poll() is None:
# #                                 process.kill()
# #                         except:
# #                             process.kill()
# #                         return False
                        
# #                     # Check for overall timeout
# #                     if time_since_progress > overall_timeout_seconds:
# #                         logger.error(f"ORB-SLAM3 overall timeout after {overall_timeout_minutes} minutes")
# #                         logger.error(f"Last 10 output lines: {all_output[-10:]}")
# #                         try:
# #                             process.terminate()
# #                             await asyncio.sleep(10)
# #                             if process.poll() is None:
# #                                 process.kill()
# #                         except:
# #                             process.kill()
# #                         return False
                    
# #                     # Check for output silence
# #                     silent_timeout_seconds = settings.orbslam_silent_timeout_minutes * 60
# #                     if time_since_output > silent_timeout_seconds:
# #                         logger.error(f"ORB-SLAM3 silent timeout after {settings.orbslam_silent_timeout_minutes} minutes")
# #                         logger.error(f"Last 10 output lines: {all_output[-10:]}")
# #                         try:
# #                             process.terminate()
# #                             await asyncio.sleep(5)
# #                             if process.poll() is None:
# #                                 process.kill()
# #                         except:
# #                             process.kill()
# #                         return False
                    
# #                     await asyncio.sleep(0.1)
                    
# #                 except Exception as read_error:
# #                     logger.warning(f"Error reading ORB-SLAM3 output: {str(read_error)}")
# #                     break
            
# #             # Get final return code
# #             return_code = process.poll()
# #             logger.info(f"ORB-SLAM3 mono_euroc finished with return code: {return_code}")
# #             logger.info(f"Total output lines processed: {total_output_lines}")
            
# #             # Log all output for debugging if failed
# #             if return_code != 0:
# #                 logger.error(f"ORB-SLAM3 FAILED - Full output:")
# #                 for i, line in enumerate(all_output[-50:]):  # Last 50 lines
# #                     logger.error(f"  [{i+1}]: {line}")
            
# #             # Check for trajectory files in ORB-SLAM3 base directory
# #             trajectory_files = [
# #                 f"{self.orbslam_path}/KeyFrameTrajectory.txt",
# #                 f"{self.orbslam_path}/CameraTrajectory.txt"
# #             ]
            
# #             found_files = []
# #             for traj_file in trajectory_files:
# #                 if os.path.exists(traj_file):
# #                     size = os.path.getsize(traj_file)
# #                     logger.info(f"Trajectory file found: {traj_file} ({size} bytes)")
# #                     found_files.append(traj_file)
            
# #             if found_files and return_code == 0:
# #                 logger.info(f"ORB-SLAM3 mono_euroc completed successfully with {len(found_files)} trajectory files")
# #                 return True
# #             else:
# #                 logger.error(f"ORB-SLAM3 failed - Return code: {return_code}, Files found: {len(found_files)}")
# #                 return False
                
# #         except Exception as e:
# #             logger.error(f"ORB-SLAM3 mono_euroc execution failed: {str(e)}")
# #             return False
    
# #     async def _download_video_to_server(self, s3_url: str, capture_id: int) -> Optional[str]:
# #         """Download video to server."""
# #         try:
# #             # Create video directory
# #             video_dir = f"{self.orbslam_path}/capture_{capture_id}_video"
# #             os.makedirs(video_dir, exist_ok=True)
            
# #             video_path = f"{video_dir}/input_video.mp4"
            
# #             logger.info(f"Downloading from S3...")
# #             logger.info(f"Target: {video_path}")
            
# #             response = requests.get(s3_url, stream=True)
# #             response.raise_for_status()
            
# #             total_size = int(response.headers.get('content-length', 0))
# #             downloaded = 0
            
# #             with open(video_path, 'wb') as f:
# #                 for chunk in response.iter_content(chunk_size=8192):
# #                     f.write(chunk)
# #                     downloaded += len(chunk)
                    
# #                     # Log progress every 50MB
# #                     if downloaded % (50 * 1024 * 1024) == 0:
# #                         progress = (downloaded / total_size * 100) if total_size > 0 else 0
# #                         logger.info(f"Download: {progress:.1f}% ({downloaded / (1024*1024):.1f}MB)")
            
# #             final_size = os.path.getsize(video_path)
# #             logger.info(f"Download complete: {final_size / (1024*1024):.2f} MB")
            
# #             return video_path
            
# #         except Exception as e:
# #             logger.error(f"Download failed: {str(e)}")
# #             return None
    
# #     async def _upload_trajectory_to_s3(self, capture_id: int, project_id: int) -> Optional[Dict]:
# #         """Upload trajectory files to S3 and return URLs."""
# #         try:
# #             # Define S3 paths
# #             s3_prefix = f"{settings.s3_prefix}{project_id}/captures/{capture_id}/trajectories/"
# #             timestamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
            
# #             # Upload only keyframe trajectory (as specified)
# #             trajectory_files = {
# #                 'keyframe_trajectory': f"{self.orbslam_path}/KeyFrameTrajectory.txt"
# #             }
            
# #             uploaded_files = {}
            
# #             for file_type, local_path in trajectory_files.items():
# #                 if os.path.exists(local_path):
# #                     s3_key = f"{s3_prefix}{file_type}_{timestamp}.txt"
                    
# #                     try:
# #                         self.s3_client.upload_file(
# #                             local_path, 
# #                             settings.s3_bucket_name, 
# #                             s3_key,
# #                             ExtraArgs={'ACL': 'public-read'}
# #                         )
                        
# #                         public_url = f"https://{settings.s3_bucket_name}.s3.{settings.aws_region}.amazonaws.com/{s3_key}"
                        
# #                         uploaded_files[file_type] = {
# #                             's3_key': s3_key,
# #                             's3_url': public_url,
# #                             'file_size': os.path.getsize(local_path),
# #                             'upload_timestamp': datetime.now(timezone.utc).isoformat()
# #                         }
                        
# #                         logger.info(f"Uploaded {file_type} to S3: {public_url}")
                        
# #                     except ClientError as e:
# #                         logger.error(f"Failed to upload {file_type} to S3: {str(e)}")
# #                         continue
# #                 else:
# #                     logger.warning(f"Trajectory file not found: {local_path}")
            
# #             if uploaded_files:
# #                 # Also create and upload JSON trajectory data
# #                 json_trajectory = await self._create_json_trajectory(capture_id)
# #                 if json_trajectory:
# #                     json_s3_key = f"{s3_prefix}trajectory_data_{timestamp}.json"
                    
# #                     # Save JSON to temporary file
# #                     temp_json_path = f"/tmp/trajectory_{capture_id}_{timestamp}.json"
# #                     with open(temp_json_path, 'w') as f:
# #                         json.dump(json_trajectory, f, indent=2)
                    
# #                     try:
# #                         self.s3_client.upload_file(
# #                             temp_json_path,
# #                             settings.s3_bucket_name,
# #                             json_s3_key,
# #                             ExtraArgs={'ACL': 'public-read', 'ContentType': 'application/json'}
# #                         )
                        
# #                         json_public_url = f"https://{settings.s3_bucket_name}.s3.{settings.aws_region}.amazonaws.com/{json_s3_key}"
                        
# #                         uploaded_files['trajectory_json'] = {
# #                             's3_key': json_s3_key,
# #                             's3_url': json_public_url,
# #                             'file_size': os.path.getsize(temp_json_path),
# #                             'upload_timestamp': datetime.now(timezone.utc).isoformat()
# #                         }
                        
# #                         # Clean up temp file
# #                         os.remove(temp_json_path)
                        
# #                         logger.info(f"Uploaded JSON trajectory to S3: {json_public_url}")
                        
# #                     except ClientError as e:
# #                         logger.error(f"Failed to upload JSON trajectory to S3: {str(e)}")
            
# #             return uploaded_files if uploaded_files else None
            
# #         except Exception as e:
# #             logger.error(f"S3 trajectory upload failed: {str(e)}")
# #             return None

# #     async def _create_json_trajectory(self, capture_id: int) -> Optional[Dict]:
# #         """Create comprehensive JSON trajectory data from keyframes."""
# #         try:
# #             trajectory_data = await self._extract_trajectory_data(capture_id)
# #             if not trajectory_data:
# #                 return None
            
# #             keyframe_points = trajectory_data.get("keyframe_trajectory", [])

# #             enhanced_trajectory = {
# #                 "metadata": {
# #                     "capture_id": capture_id,
# #                     "processing_timestamp": datetime.now(timezone.utc).isoformat(),
# #                     "orbslam_version": "ORB-SLAM3",
# #                     "coordinate_system": "camera_frame",
# #                     "config_used": "Insta360_X3.yaml",
# #                     "units": {
# #                         "position": "meters",
# #                         "orientation": "quaternion",
# #                         "timestamp": "nanoseconds"
# #                     }
# #                 },
# #                 "trajectory": keyframe_points,
# #                 "statistics": {
# #                     "total_keyframes": len(keyframe_points),
# #                     "duration_seconds": 0,
# #                     "total_distance_meters": 0
# #                 },
# #                 "processing_info": trajectory_data.get("processing_info", {})
# #             }
            
# #             # Calculate statistics if points exist
# #             if keyframe_points:
# #                 if len(keyframe_points) > 1:
# #                     # Convert nanoseconds to seconds for duration
# #                     start_time = keyframe_points[0]["timestamp"] / 1000000000
# #                     end_time = keyframe_points[-1]["timestamp"] / 1000000000
# #                     enhanced_trajectory["statistics"]["duration_seconds"] = end_time - start_time
                
# #                 # Calculate total distance
# #                 total_distance = 0
# #                 for i in range(1, len(keyframe_points)):
# #                     prev_point = keyframe_points[i-1]
# #                     curr_point = keyframe_points[i]
                    
# #                     dx = curr_point["x"] - prev_point["x"]
# #                     dy = curr_point["y"] - prev_point["y"]
# #                     dz = curr_point["z"] - prev_point["z"]
                    
# #                     distance = (dx**2 + dy**2 + dz**2)**0.5
# #                     total_distance += distance
                
# #                 enhanced_trajectory["statistics"]["total_distance_meters"] = round(total_distance, 3)
            
# #             return enhanced_trajectory
            
# #         except Exception as e:
# #             logger.error(f"JSON trajectory creation failed: {str(e)}")
# #             return None
    
# #     async def _extract_trajectory_data(self, capture_id: int) -> Optional[Dict]:
# #         """Extract keyframe trajectory data from ORB-SLAM3 output."""
# #         try:
# #             trajectory_file = f"{self.orbslam_path}/KeyFrameTrajectory.txt"
            
# #             if not os.path.exists(trajectory_file):
# #                 logger.error(f"KeyFrame Trajectory file not found: {trajectory_file}")
# #                 return None
            
# #             trajectory_data = {
# #                 "keyframe_trajectory": [],
# #                 "processing_info": {
# #                     "capture_id": capture_id,
# #                     "processed_at": datetime.now(timezone.utc).isoformat(),
# #                     "environment": settings.environment,
# #                     "config_used": "Insta360_X3.yaml"
# #                 }
# #             }
            
# #             with open(trajectory_file, 'r') as f:
# #                 lines = f.readlines()
            
# #             points = []
# #             for line in lines:
# #                 if line.strip() and not line.startswith('#'):
# #                     parts = line.strip().split()
# #                     if len(parts) >= 8:  # KeyFrame format: timestamp tx ty tz qx qy qz qw
# #                         try:
# #                             point = {
# #                                 "timestamp": float(parts[0]),  # Usually in nanoseconds
# #                                 "x": float(parts[1]),
# #                                 "y": float(parts[2]),
# #                                 "z": float(parts[3]),
# #                                 "qx": float(parts[4]),
# #                                 "qy": float(parts[5]),
# #                                 "qz": float(parts[6]),
# #                                 "qw": float(parts[7])
# #                             }
# #                             points.append(point)
# #                         except ValueError:
# #                             continue
            
# #             trajectory_data["keyframe_trajectory"] = points
            
# #             if len(points) > 0:
# #                 logger.info(f"Extracted {len(points)} keyframe trajectory points")
# #                 return trajectory_data
# #             else:
# #                 logger.error(f"No valid keyframe trajectory points found")
# #                 return None
                
# #         except Exception as e:
# #             logger.error(f"Trajectory extraction failed: {str(e)}")
# #             return None
    
# #     async def _cleanup_partial_results(self, capture_id: int):
# #         """Clean up partial ORB-SLAM3 results from failed attempts."""
# #         try:
# #             trajectory_files = [
# #                 f"{self.orbslam_path}/KeyFrameTrajectory.txt",
# #                 f"{self.orbslam_path}/CameraTrajectory.txt"
# #             ]
            
# #             for traj_file in trajectory_files:
# #                 if os.path.exists(traj_file):
# #                     try:
# #                         os.remove(traj_file)
# #                         logger.info(f"Cleaned partial trajectory file: {traj_file}")
# #                     except Exception as e:
# #                         logger.warning(f"Could not clean trajectory file {traj_file}: {str(e)}")
                        
# #         except Exception as e:
# #             logger.warning(f"Partial cleanup warning: {str(e)}")

# #     async def _cleanup_files(self, video_path: str, euroc_dataset_path: str, capture_id: int):
# #         """Clean up temporary files after processing."""
# #         try:
# #             # Clean video directory
# #             if video_path and os.path.exists(os.path.dirname(video_path)):
# #                 shutil.rmtree(os.path.dirname(video_path))
# #                 logger.info(f"Cleaned video directory")
            
# #             # Clean EuRoC dataset directory
# #             if euroc_dataset_path and os.path.exists(euroc_dataset_path):
# #                 shutil.rmtree(euroc_dataset_path)
# #                 logger.info(f"Cleaned EuRoC dataset directory")
                
# #         except Exception as e:
# #             logger.warning(f"Cleanup warning: {str(e)}")


# # # Create instance
# # orbslam_processor = ORBSLAMProcessor()

# import asyncio
# import os
# import json
# import re
# import subprocess
# import tempfile
# import time
# import requests
# import shutil
# import boto3
# from botocore.exceptions import ClientError
# import uuid
# from datetime import datetime, timezone
# from typing import Dict, Any, Optional
# from utils.logger import logger
# from settings import settings

# class SLAMProgressMonitor:
#     """Progress monitor for ORB-SLAM3 processing with real-time updates."""
    
#     def __init__(self):
#         self.progress_patterns = [
#             r'Frame\s*(\d+)\s*/\s*(\d+)',
#             r'Processing frame:\s*(\d+)\s*of\s*(\d+)',
#             r'Processed\s*(\d+)\s*frames',
#             r'KeyFrame\s*(\d+)\s*created',
#             r'Map points:\s*(\d+)',
#             r'Tracking.*?(\d+)%',
#             r'Bundle Adjustment.*?(\d+)%',
#             r'Loop Closure.*?(\d+)%',
#         ]
#         self.stage_weights = {
#             'initialization': 10, 'tracking': 60, 'mapping': 20, 'optimization': 10
#         }
#         self.current_stage = 'initialization'
    
#     def extract_progress_from_output(self, output_line: str) -> Optional[Dict[str, Any]]:
#         output_lower = output_line.lower().strip()
#         if 'system ready' in output_lower or 'slam initialized' in output_lower:
#             self.current_stage = 'tracking'
#             return {'stage': 'tracking', 'message': 'SLAM system initialized, starting tracking'}
#         elif 'bundle adjustment' in output_lower:
#             self.current_stage = 'mapping'
#             return {'stage': 'mapping', 'message': 'Bundle adjustment in progress'}
#         elif 'loop closure' in output_lower or 'global ba' in output_lower:
#             self.current_stage = 'optimization'
#             return {'stage': 'optimization', 'message': 'Loop closure and optimization'}
#         elif 'trajectory saved' in output_lower or 'saving trajectory' in output_lower:
#             return {'stage': 'complete', 'progress': 100, 'message': 'Trajectory generation complete'}
        
#         for pattern in self.progress_patterns:
#             match = re.search(pattern, output_lower, re.IGNORECASE)
#             if match:
#                 if len(match.groups()) == 2:
#                     current, total = int(match.group(1)), int(match.group(2))
#                     if total > 0:
#                         frame_progress = (current / total) * 100
#                         overall_progress = self._calculate_overall_progress(frame_progress)
#                         return {'stage': self.current_stage, 'progress': min(overall_progress, 99), 'frames_processed': current, 'total_frames': total, 'message': f'Processing frame {current}/{total}'}
#                 elif len(match.groups()) == 1:
#                     value = int(match.group(1))
#                     if 'keyframe' in output_lower:
#                         keyframe_progress = min((value / 50) * 100, 95)
#                         overall_progress = self._calculate_overall_progress(keyframe_progress)
#                         return {'stage': self.current_stage, 'progress': min(overall_progress, 99), 'keyframes': value, 'message': f'{value} keyframes created'}
#         return None
    
#     def _calculate_overall_progress(self, stage_progress: float) -> int:
#         stage_start_percent = {'initialization': 0, 'tracking': 10, 'mapping': 70, 'optimization': 90}
#         start_percent = stage_start_percent.get(self.current_stage, 0)
#         stage_weight = self.stage_weights.get(self.current_stage, 10)
#         progress_in_stage = (stage_progress / 100) * stage_weight
#         overall_progress = start_percent + progress_in_stage
#         return min(int(overall_progress), 99)
    
#     async def update_capture_progress(self, capture_id: int, progress_info: Dict[str, Any]):
#         db = None
#         try:
#             from database import get_db; from tables import Capture
#             db = next(get_db())
#             capture = db.query(Capture).filter(Capture.id == capture_id).first()
#             if capture:
#                 old_progress = getattr(capture, 'orbslam_progress', 0) or 0
#                 capture.orbslam_progress = progress_info.get('progress', old_progress)
#                 capture.orbslam_keyframes = progress_info.get('keyframes', capture.orbslam_keyframes or 0)
#                 capture.orbslam_stage = progress_info.get('stage', 'processing')
#                 db.commit()
#                 logger.info(f"SLAM PROGRESS UPDATE: Capture {capture_id} = {old_progress}% → {capture.orbslam_progress}% [{capture.orbslam_stage}]")
#         except Exception as e:
#             logger.error(f"SLAM PROGRESS UPDATE FAILED: Capture {capture_id} - {str(e)}")
#         finally:
#             if db: db.close()

# slam_progress_monitor = SLAMProgressMonitor()

# class ORBSLAMProcessor:
#     def __init__(self):
#         if settings.orbslam_available:
#             self.orbslam_path = settings.orbslam_base_path
#             self.vocabulary_path = settings.orbslam_vocabulary
#             self.config_path = settings.orbslam_config
#             self.mono_executable = settings.orbslam_executable
#             logger.info(f"ORB-SLAM3 Configuration ({settings.environment}):")
#             logger.info(f"   Base path: {self.orbslam_path}")
#             self.s3_client = boto3.client('s3', aws_access_key_id=settings.aws_access_key_id, aws_secret_access_key=settings.aws_secret_access_key, region_name=settings.aws_region)
#             self._validate_paths()
#         else:
#             logger.info(f"ORB-SLAM3 not available on {settings.environment}")
#             self.orbslam_path = None; self.s3_client = None
        
#     def _validate_paths(self):
#         paths_to_check = {"ORB-SLAM3 base": self.orbslam_path, "Vocabulary": self.vocabulary_path, "Config": self.config_path, "Executable": self.mono_executable}
#         if not all(p and os.path.exists(p) for p in paths_to_check.values()):
#             logger.error(f"ORB-SLAM3 setup incomplete on {settings.environment}")
    
#     async def process_video(self, front_lens_video: Dict, capture_id: int) -> Optional[Dict]:
#         if not settings.orbslam_available:
#             return {"status": "skipped", "reason": f"ORB-SLAM3 not available on {settings.environment}"}
        
#         logger.info(f"Starting ORB-SLAM3 mono_euroc processing for capture {capture_id}")
#         await slam_progress_monitor.update_capture_progress(capture_id, {'progress': 0, 'stage': 'initialization'})
        
#         try:
#             video_path = await self._download_video_to_server(front_lens_video['s3_url'], capture_id)
#             if not video_path: return None
            
#             euroc_dataset_path = await self._create_euroc_dataset(video_path, capture_id)
#             if not euroc_dataset_path: return None
            
#             success = await self._run_orbslam_mono_euroc(euroc_dataset_path, capture_id)
#             if not success: return None
            
#             trajectory = await self._extract_trajectory_data(capture_id)
#             if not trajectory: return None
            
#             project_id = front_lens_video.get('project_id')
#             s3_upload_result = await self._upload_trajectory_to_s3(capture_id, project_id)
#             if s3_upload_result: trajectory['s3_files'] = s3_upload_result
            
#             await self._cleanup_files(video_path, euroc_dataset_path, capture_id)
#             await slam_progress_monitor.update_capture_progress(capture_id, {'progress': 100, 'stage': 'complete'})
            
#             logger.info(f"ORB-SLAM3 PROCESSING COMPLETED for capture {capture_id}")
#             return trajectory
#         except Exception as e:
#             logger.error(f"ORB-SLAM3 CRITICAL ERROR for capture {capture_id}: {str(e)}")
#             await slam_progress_monitor.update_capture_progress(capture_id, {'progress': 0, 'stage': 'failed', 'message': str(e)})
#             return None
    
#     async def _create_euroc_dataset(self, video_path: str, capture_id: int) -> Optional[str]:
#         """
#         FIXED: Creates a proper EuRoC format dataset, including the critical step of
#         renaming image files to match their timestamps.
#         """
#         try:
#             dataset_dir = f"{self.orbslam_path}/capture_{capture_id}_euroc"
#             cam0_dir = f"{dataset_dir}/mav0/cam0"
#             data_dir = f"{cam0_dir}/data"
            
#             if os.path.exists(dataset_dir): shutil.rmtree(dataset_dir)
#             os.makedirs(data_dir, exist_ok=True)
            
#             logger.info(f"STEP 2.1: Extracting frames from video...")
            
#             # --- CRITICAL FIX 1: Resolution MUST match the YAML file ---
#             frames_cmd = [
#                 "ffmpeg", "-y", "-i", video_path,
#                 "-vf", "scale=1024:1024,format=gray",  # Match Insta360_X3.yaml (1024x1024)
#                 "-q:v", "2",
#                 f"{data_dir}/%010d.png" # Create sequential files first
#             ]
            
#             result = subprocess.run(frames_cmd, capture_output=True, text=True, timeout=1800)
#             if result.returncode != 0:
#                 logger.error(f"Frame extraction failed: {result.stderr}"); return None
            
#             frame_files = sorted([f for f in os.listdir(data_dir) if f.endswith('.png')])
#             if not frame_files:
#                 logger.error(f"No frames were extracted from video"); return None
            
#             logger.info(f"STEP 2.2: Generating timestamps file...")
#             timestamps_file = f"{cam0_dir}/times.txt"
            
#             # Get FPS for accurate timestamp calculation
#             fps_result = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=r_frame_rate", "-of", "default=noprint_wrappers=1:nokey=1", video_path], capture_output=True, text=True)
#             fps_str = fps_result.stdout.strip()
#             fps = eval(fps_str) if fps_result.returncode == 0 and fps_str and '/' in fps_str else (float(fps_str) if fps_str else 30.0)

#             # Use a deterministic, large base timestamp to ensure validity
#             base_timestamp = 1000000000000000000 
#             with open(timestamps_file, 'w') as f:
#                 for i in range(len(frame_files)):
#                     timestamp_ns = base_timestamp + int(i * (1e9 / fps))
#                     f.write(f"{timestamp_ns}\n")
            
#             logger.info(f"STEP 2.3: Renaming {len(frame_files)} frames to match timestamps...")
#             with open(timestamps_file, 'r') as f:
#                 timestamps = [line.strip() for line in f.readlines()]
            
#             if len(frame_files) != len(timestamps):
#                 logger.error(f"CRITICAL MISMATCH: {len(frame_files)} frames vs {len(timestamps)} timestamps."); return None

#             for i, frame_file in enumerate(frame_files):
#                 src_path = os.path.join(data_dir, frame_file)
#                 dst_path = os.path.join(data_dir, f"{timestamps[i]}.png")
#                 os.rename(src_path, dst_path)
            
#             logger.info("STEP 2.3 SUCCESS: All frames renamed.")

#             if self._verify_euroc_structure(dataset_dir):
#                 return dataset_dir
#             else:
#                 logger.error("EuRoC structure verification failed"); return None
            
#         except Exception as e:
#             logger.error(f"EuRoC dataset creation failed: {str(e)}"); return None

#     def _verify_euroc_structure(self, dataset_dir: str) -> bool:
#         required_paths = [f"{dataset_dir}/mav0/cam0/data", f"{dataset_dir}/mav0/cam0/times.txt"]
#         for path in required_paths:
#             if not os.path.exists(path): logger.error(f"Missing required EuRoC path: {path}"); return False
        
#         frames = [f for f in os.listdir(f"{dataset_dir}/mav0/cam0/data") if f.endswith('.png')]
#         with open(f"{dataset_dir}/mav0/cam0/times.txt", 'r') as f:
#             timestamp_lines = f.readlines()
        
#         if not frames: logger.error(f"No frames found"); return False
#         if len(frames) != len(timestamp_lines): logger.error(f"Mismatch: {len(frames)} frames vs {len(timestamp_lines)} timestamps"); return False

#         # Verify the first filename matches the first timestamp
#         first_frame_name = sorted(frames)[0].replace('.png', '')
#         first_timestamp = timestamp_lines[0].strip()
#         if first_frame_name != first_timestamp:
#             logger.error(f"CRITICAL FILENAME MISMATCH! Frame: '{first_frame_name}', Timestamp: '{first_timestamp}'"); return False
        
#         logger.info(f"✅ EuRoC structure verified: {len(frames)} frames with matching, timestamped filenames.")
#         return True
    
#     async def _run_orbslam_mono_euroc(self, euroc_dataset_path: str, capture_id: int) -> bool:
#         try:
#             if not self._verify_euroc_structure(euroc_dataset_path): return False
#             data_dir = f"{euroc_dataset_path}/mav0/cam0/data"
#             frame_count = len([f for f in os.listdir(data_dir) if f.endswith('.png')])
            
#             timestamps_file = f"{euroc_dataset_path}/mav0/cam0/times.txt"
#             cmd = [self.mono_executable, self.vocabulary_path, self.config_path, euroc_dataset_path, timestamps_file]
            
#             # --- CRITICAL FIX: Set headless environment variables ---
#             env = os.environ.copy()
#             env['PANGOLIN_WINDOW_URI'] = 'headless://'
            
#             logger.info(f"Starting ORB-SLAM3 mono_euroc with {frame_count} frames in headless mode...")
            
#             process = subprocess.Popen(cmd, cwd=self.orbslam_path, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, env=env, bufsize=1, universal_newlines=True)
            
#             while True:
#                 if process.poll() is not None: break
#                 line = process.stdout.readline()
#                 if line:
#                     logger.info(f"ORB-SLAM3: {line.strip()}")
#                     progress_info = slam_progress_monitor.extract_progress_from_output(line)
#                     if progress_info: await slam_progress_monitor.update_capture_progress(capture_id, progress_info)
#                 else: break
            
#             return_code = process.poll()
#             keyframe_file = f"{self.orbslam_path}/KeyFrameTrajectory.txt"
#             if return_code == 0 and os.path.exists(keyframe_file) and os.path.getsize(keyframe_file) > 0:
#                 logger.info(f"ORB-SLAM3 completed successfully.")
#                 return True
#             else:
#                 logger.error(f"ORB-SLAM3 failed with return code: {return_code}. Keyframe file found: {os.path.exists(keyframe_file)}")
#                 return False
#         except Exception as e:
#             logger.error(f"ORB-SLAM3 execution failed: {str(e)}"); return False

#     async def _download_video_to_server(self, s3_url: str, capture_id: int) -> Optional[str]:
#         try:
#             video_dir = f"{self.orbslam_path}/capture_{capture_id}_video"
#             os.makedirs(video_dir, exist_ok=True)
#             video_path = f"{video_dir}/input_video.mp4"
#             with requests.get(s3_url, stream=True) as r:
#                 r.raise_for_status()
#                 with open(video_path, 'wb') as f:
#                     for chunk in r.iter_content(chunk_size=8192): f.write(chunk)
#             return video_path
#         except Exception as e:
#             logger.error(f"Download failed: {str(e)}"); return None

#     async def _upload_trajectory_to_s3(self, capture_id: int, project_id: int) -> Optional[Dict]:
#         try:
#             s3_prefix = f"{settings.s3_prefix}{project_id}/captures/{capture_id}/trajectories/"
#             timestamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
#             uploaded_files = {}
#             local_path = f"{self.orbslam_path}/KeyFrameTrajectory.txt"
#             if os.path.exists(local_path):
#                 s3_key = f"{s3_prefix}keyframe_trajectory_{timestamp}.txt"
#                 self.s3_client.upload_file(local_path, settings.s3_bucket_name, s3_key, ExtraArgs={'ACL': 'public-read'})
#                 uploaded_files['keyframe_trajectory'] = {'s3_key': s3_key, 's3_url': f"https://{settings.s3_bucket_name}.s3.amazonaws.com/{s3_key}"}
#             json_trajectory = await self._create_json_trajectory(capture_id)
#             if json_trajectory:
#                 with tempfile.NamedTemporaryFile(mode='w', delete=False, suffix=".json") as tmp:
#                     json.dump(json_trajectory, tmp, indent=2); tmp_path = tmp.name
#                 json_s3_key = f"{s3_prefix}trajectory_summary_{timestamp}.json"
#                 self.s3_client.upload_file(tmp_path, settings.s3_bucket_name, json_s3_key, ExtraArgs={'ACL': 'public-read', 'ContentType': 'application/json'})
#                 uploaded_files['trajectory_json'] = {'s3_key': json_s3_key, 's3_url': f"https://{settings.s3_bucket_name}.s3.amazonaws.com/{json_s3_key}"}
#                 os.unlink(tmp_path)
#             return uploaded_files
#         except Exception as e:
#             logger.error(f"S3 trajectory upload failed: {str(e)}"); return None

#     async def _create_json_trajectory(self, capture_id: int) -> Optional[Dict]:
#         return await self._extract_trajectory_data(capture_id)

#     async def _extract_trajectory_data(self, capture_id: int) -> Optional[Dict]:
#         try:
#             trajectory_file = f"{self.orbslam_path}/KeyFrameTrajectory.txt"
#             if not os.path.exists(trajectory_file): return None
#             points = []
#             with open(trajectory_file, 'r') as f:
#                 for line in f:
#                     parts = line.strip().split()
#                     if len(parts) >= 8:
#                         points.append({"timestamp": float(parts[0]), "x": float(parts[1]), "y": float(parts[2]), "z": float(parts[3]), "qx": float(parts[4]), "qy": float(parts[5]), "qz": float(parts[6]), "qw": float(parts[7])})
#             return {"keyframe_trajectory": points} if points else None
#         except Exception as e:
#             logger.error(f"Trajectory extraction failed: {str(e)}"); return None

#     async def _cleanup_files(self, video_path: str, euroc_dataset_path: str, capture_id: int):
#         if video_path and os.path.exists(os.path.dirname(video_path)): shutil.rmtree(os.path.dirname(video_path))
#         if euroc_dataset_path and os.path.exists(euroc_dataset_path): shutil.rmtree(euroc_dataset_path)

# orbslam_processor = ORBSLAMProcessor()