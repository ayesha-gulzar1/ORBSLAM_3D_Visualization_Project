from sqlalchemy.orm import Session
from typing import Optional, Dict, Any, List
from tables import ProjectFile, Capture
from utils.logger import logger


class VideoHelper:
    """Helper class for video-related operations with immediate front lens detection."""
    
    @staticmethod
    def get_all_videos_for_capture(capture_id: int, db: Session) -> List[ProjectFile]:
      
        try:
            video_files = db.query(ProjectFile).filter(
                ProjectFile.capture_id == capture_id,
                ProjectFile.file_type.like('%video%'),
                ProjectFile.file_name.like('%.insv')
            ).all()
            
            logger.info(f"Found {len(video_files)} video files for capture {capture_id}")
            return video_files
            
        except Exception as e:
            logger.error(f"Error getting videos for capture {capture_id}: {str(e)}")
            return []

    @staticmethod
    def is_front_lens_video(filename: str) -> bool:
      
        try:
            if filename and '00' in filename:
                logger.info(f"✅ Front lens video detected: {filename}")
                return True
            else:
                logger.info(f"📹 Regular video (not front lens): {filename}")
                return False
                
        except Exception as e:
            logger.error(f"Error checking if video is front lens: {str(e)}")
            return False

    @staticmethod
    def find_front_lens_video(video_files: List[ProjectFile]) -> Optional[ProjectFile]:
      
        try:
            for video_file in video_files:
                if VideoHelper.is_front_lens_video(video_file.file_name):
                    logger.info(f"Found front lens video: {video_file.file_name}")
                    return video_file
            
            logger.warning("No front lens video (with '00') found in provided files")
            return None
            
        except Exception as e:
            logger.error(f"Error finding front lens video: {str(e)}")
            return None

    @staticmethod
    def get_front_lens_video_for_capture(capture_id: int, db: Session) -> Optional[Dict[str, Any]]:
     
        try:
            # Get all videos for this capture
            video_files = VideoHelper.get_all_videos_for_capture(capture_id, db)
            
            if not video_files:
                logger.warning(f"No videos found for capture {capture_id}")
                return None
            
            # Find front lens video (regardless of total count)
            front_lens_video = VideoHelper.find_front_lens_video(video_files)
            
            if not front_lens_video:
                logger.info(f"No front lens video found for capture {capture_id}")
                return None
                
            # Convert to response format
            return VideoHelper.convert_video_to_response(front_lens_video)
            
        except Exception as e:
            logger.error(f"Error getting front lens video for capture {capture_id}: {str(e)}")
            return None

    @staticmethod
    def get_front_lens_video_immediate(capture_id: int, filename: str, db: Session) -> Optional[Dict[str, Any]]:
        """
        Get the front lens video for a capture immediately after upload.
        This doesn't require multiple videos, just finds the front lens video that was just uploaded.
        
        Args:
            capture_id: The ID of the capture
            filename: The filename that was just uploaded
            db: Database session
            
        Returns:
            Dictionary containing front lens video info or None if not found
        """
        try:
            # First check if the uploaded file is a front lens video
            if not VideoHelper.is_front_lens_video(filename):
                logger.info(f"📹 Uploaded file is not a front lens video: {filename}")
                return None
            
            # Find the video file that was just uploaded
            video_file = db.query(ProjectFile).filter(
                ProjectFile.capture_id == capture_id,
                ProjectFile.file_name == filename,
                ProjectFile.file_type.like('%video%')
            ).first()
            
            if video_file:
                logger.info(f"✅ Found front lens video immediately: {video_file.file_name}")
                return VideoHelper.convert_video_to_response(video_file)
            else:
                logger.warning(f"⚠️ Could not find uploaded front lens video in database: {filename}")
                return None
                
        except Exception as e:
            logger.error(f"Error getting immediate front lens video for capture {capture_id}: {str(e)}")
            return None

    @staticmethod
    def convert_video_to_response(video_file: ProjectFile) -> Dict[str, Any]:
        """
        Convert ProjectFile object to response dictionary.
        
        Args:
            video_file: ProjectFile object
            
        Returns:
            Dictionary containing video information
        """
        return {
            "id": video_file.id,
            "file_name": video_file.file_name,
            "s3_url": video_file.s3_url,
            "s3_key": video_file.s3_key,
            "file_size": video_file.file_size,
            "file_type": video_file.file_type,
            "created_at": video_file.created_at,
            "uploaded_at": video_file.uploaded_at,
            "is_front_lens": VideoHelper.is_front_lens_video(video_file.file_name)
        }

    @staticmethod
    def count_videos_for_capture(capture_id: int, db: Session) -> int:
       
        try:
            video_count = db.query(ProjectFile).filter(
                ProjectFile.capture_id == capture_id,
                ProjectFile.file_type.like('%video%'),
                ProjectFile.file_name.like('%.insv')
            ).count()
            
            logger.info(f"Capture {capture_id} has {video_count} videos")
            return video_count
            
        except Exception as e:
            logger.error(f"Error counting videos for capture {capture_id}: {str(e)}")
            return 0

    @staticmethod
    def check_front_lens_when_two_videos(capture_id: int, db: Session) -> Optional[Dict[str, Any]]:
        try:
            # Count videos
            video_count = VideoHelper.count_videos_for_capture(capture_id, db)
            
            # Only proceed if we have exactly 2 videos
            if video_count == 2:
                logger.info(f"✅ LEGACY: Capture {capture_id} has 2 videos, looking for front lens video")
                return VideoHelper.get_front_lens_video_for_capture(capture_id, db)
            else:
                logger.info(f"⏳ LEGACY: Capture {capture_id} does not have 2 videos yet ({video_count} videos)")
                return None
                
        except Exception as e:
            logger.error(f"Error checking videos for capture {capture_id}: {str(e)}")
            return None

    @staticmethod
    def get_video_summary_for_capture(capture_id: int, db: Session) -> Dict[str, Any]:
        """
        Get comprehensive video summary for a capture.
        
        Args:
            capture_id: The ID of the capture
            db: Database session
            
        Returns:
            Dictionary containing video summary
        """
        try:
            video_count = VideoHelper.count_videos_for_capture(capture_id, db)
            front_lens_video = VideoHelper.get_front_lens_video_for_capture(capture_id, db)
            
            return {
                "total_videos": video_count,
                "has_front_lens_video": front_lens_video is not None,
                "front_lens_video": front_lens_video,
                "ready_for_processing": front_lens_video is not None,  # Changed: no longer requires 2 videos
                "ready_for_stitching": video_count >= 2,  # Stitching still requires 2 videos
                "videos_needed_for_stitching": max(0, 2 - video_count)
            }
            
        except Exception as e:
            logger.error(f"Error getting video summary for capture {capture_id}: {str(e)}")
            return {
                "total_videos": 0,
                "has_front_lens_video": False,
                "front_lens_video": None,
                "ready_for_processing": False,
                "ready_for_stitching": False,
                "videos_needed_for_stitching": 2
            }

    @staticmethod
    def get_all_video_info_for_capture(capture_id: int, db: Session) -> Dict[str, Any]:
        """
        Get detailed information about all videos for a capture.
        
        Args:
            capture_id: The ID of the capture
            db: Database session
            
        Returns:
            Dictionary containing detailed video information
        """
        try:
            all_videos = VideoHelper.get_all_videos_for_capture(capture_id, db)
            front_lens_video = None
            back_lens_videos = []
            
            for video in all_videos:
                video_info = VideoHelper.convert_video_to_response(video)
                if VideoHelper.is_front_lens_video(video.file_name):
                    front_lens_video = video_info
                else:
                    back_lens_videos.append(video_info)
            
            return {
                "total_videos": len(all_videos),
                "front_lens_video": front_lens_video,
                "back_lens_videos": back_lens_videos,
                "has_front_lens": front_lens_video is not None,
                "has_back_lens": len(back_lens_videos) > 0,
                "ready_for_orbslam": front_lens_video is not None,
                "ready_for_stitching": len(all_videos) >= 2
            }
            
        except Exception as e:
            logger.error(f"Error getting all video info for capture {capture_id}: {str(e)}")
            return {
                "total_videos": 0,
                "front_lens_video": None,
                "back_lens_videos": [],
                "has_front_lens": False,
                "has_back_lens": False,
                "ready_for_orbslam": False,
                "ready_for_stitching": False
            }