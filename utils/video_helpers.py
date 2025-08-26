from sqlalchemy.orm import Session
from typing import Optional, Dict, Any, List
from tables import ProjectFile, Capture
from utils.logger import logger
import re


class VideoHelper:
    """Helper class for video-related operations with corrected front lens detection."""
    
    @staticmethod
    def get_all_videos_for_capture(capture_id: int, db: Session) -> List[ProjectFile]:
        """Get all video files for a capture."""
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
        """
        CORRECTED: Properly detect front lens videos from Insta360 cameras.
        
        Front lens videos contain _00_ pattern
        Back lens videos contain _10_ pattern
        
        Examples:
        - VID_20250721_145813_00_002.insv -> FRONT LENS (True)
        - VID_20250721_145813_10_002.insv -> BACK LENS (False)
        """
        if not filename:
            return False
            
        # Must be an Insta360 video file
        if not filename.lower().endswith('.insv'):
            return False
        
        filename_lower = filename.lower()
        
        # CRITICAL FIX: Check for _00_ pattern (front lens)
        if '_00_' in filename_lower:
            logger.info(f"FRONT LENS video detected: {filename}")
            return True
        
        # Explicitly check for back lens pattern to be sure
        if '_10_' in filename_lower:
            logger.info(f"BACK LENS video (not front): {filename}")
            return False
        
        # If no clear pattern, default to False
        logger.warning(f"Unknown lens type for video: {filename}")
        return False

    @staticmethod
    def get_lens_type(filename: str) -> Optional[str]:
        """
        Determine the lens type from filename.
        
        Returns:
            'front', 'back', or None if undetermined
        """
        if not filename or not filename.lower().endswith('.insv'):
            return None
            
        filename_lower = filename.lower()
        
        # Check for front lens (_00_)
        if '_00_' in filename_lower:
            return 'front'
        
        # Check for back lens (_10_)
        if '_10_' in filename_lower:
            return 'back'
        
        return None

    @staticmethod
    def find_front_lens_video(video_files: List[ProjectFile]) -> Optional[ProjectFile]:
        """Find the front lens video from a list of video files."""
        try:
            for video_file in video_files:
                if VideoHelper.is_front_lens_video(video_file.file_name):
                    logger.info(f"Found front lens video: {video_file.file_name}")
                    return video_file
            
            logger.warning("No front lens video (with '_00_') found in provided files")
            return None
            
        except Exception as e:
            logger.error(f"Error finding front lens video: {str(e)}")
            return None

    @staticmethod
    def get_front_lens_video_for_capture(capture_id: int, db: Session) -> Optional[Dict[str, Any]]:
        """Get the front lens video for a capture."""
        try:
            # Get all videos for this capture
            video_files = VideoHelper.get_all_videos_for_capture(capture_id, db)
            
            if not video_files:
                logger.warning(f"No videos found for capture {capture_id}")
                return None
            
            # Find front lens video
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
        Get the front lens video immediately after upload.
        CORRECTED: Uses proper detection logic.
        """
        try:
            # CRITICAL: Use corrected detection logic
            if not VideoHelper.is_front_lens_video(filename):
                logger.info(f"Uploaded file is NOT a front lens video: {filename}")
                return None
            
            # Find the video file that was just uploaded
            video_file = db.query(ProjectFile).filter(
                ProjectFile.capture_id == capture_id,
                ProjectFile.file_name == filename,
                ProjectFile.file_type.like('%video%')
            ).first()
            
            if video_file:
                logger.info(f"Found front lens video immediately: {video_file.file_name}")
                return VideoHelper.convert_video_to_response(video_file)
            else:
                logger.warning(f"Could not find uploaded front lens video in database: {filename}")
                return None
                
        except Exception as e:
            logger.error(f"Error getting immediate front lens video for capture {capture_id}: {str(e)}")
            return None

    @staticmethod
    def convert_video_to_response(video_file: ProjectFile) -> Dict[str, Any]:
        """Convert ProjectFile object to response dictionary."""
        return {
            "id": video_file.id,
            "file_name": video_file.file_name,
            "s3_url": video_file.s3_url,
            "s3_key": video_file.s3_key,
            "file_size": video_file.file_size,
            "file_type": video_file.file_type,
            "project_id": video_file.project_id,
            "created_at": video_file.created_at,
            "uploaded_at": video_file.uploaded_at,
            "is_front_lens": VideoHelper.is_front_lens_video(video_file.file_name),
            "lens_type": VideoHelper.get_lens_type(video_file.file_name)
        }

    @staticmethod
    def count_videos_for_capture(capture_id: int, db: Session) -> int:
        """Count total video files for a capture."""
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
    def analyze_capture_videos(capture_id: int, db: Session) -> Dict[str, Any]:
        """
        ENHANCED: Comprehensive analysis of videos for a capture.
        """
        try:
            all_videos = VideoHelper.get_all_videos_for_capture(capture_id, db)
            
            analysis = {
                'total_videos': len(all_videos),
                'front_lens_videos': [],
                'back_lens_videos': [],
                'unknown_videos': [],
                'has_front_lens': False,
                'has_back_lens': False,
                'ready_for_slam': False,
                'ready_for_stitching': False,
                'recommended_front_lens': None,
                'video_details': []
            }
            
            for video in all_videos:
                lens_type = VideoHelper.get_lens_type(video.file_name)
                video_info = VideoHelper.convert_video_to_response(video)
                analysis['video_details'].append(video_info)
                
                if lens_type == 'front':
                    analysis['front_lens_videos'].append(video_info)
                elif lens_type == 'back':
                    analysis['back_lens_videos'].append(video_info)
                else:
                    analysis['unknown_videos'].append(video_info)
            
            # Set flags
            analysis['has_front_lens'] = len(analysis['front_lens_videos']) > 0
            analysis['has_back_lens'] = len(analysis['back_lens_videos']) > 0
            analysis['ready_for_slam'] = analysis['has_front_lens']
            analysis['ready_for_stitching'] = len(all_videos) >= 2
            
            # Set recommended front lens video
            if analysis['front_lens_videos']:
                analysis['recommended_front_lens'] = analysis['front_lens_videos'][0]
            
            logger.info(f"Video analysis for capture {capture_id}: "
                       f"Front={len(analysis['front_lens_videos'])}, "
                       f"Back={len(analysis['back_lens_videos'])}, "
                       f"Unknown={len(analysis['unknown_videos'])}")
            
            return analysis
            
        except Exception as e:
            logger.error(f"Error analyzing videos for capture {capture_id}: {str(e)}")
            return {
                'total_videos': 0,
                'front_lens_videos': [],
                'back_lens_videos': [],
                'unknown_videos': [],
                'has_front_lens': False,
                'has_back_lens': False,
                'ready_for_slam': False,
                'ready_for_stitching': False,
                'recommended_front_lens': None,
                'video_details': []
            }

    @staticmethod
    def validate_video_for_slam(filename: str) -> Dict[str, Any]:
        """
        Validate if a video file is suitable for SLAM processing.
        """
        validation = {
            'is_valid': False,
            'is_front_lens': False,
            'lens_type': None,
            'filename': filename,
            'issues': []
        }
        
        if not filename:
            validation['issues'].append("No filename provided")
            return validation
        
        if not filename.lower().endswith('.insv'):
            validation['issues'].append("Not an Insta360 video file (.insv)")
            return validation
        
        lens_type = VideoHelper.get_lens_type(filename)
        validation['lens_type'] = lens_type
        validation['is_front_lens'] = lens_type == 'front'
        
        if lens_type == 'front':
            validation['is_valid'] = True
        elif lens_type == 'back':
            validation['issues'].append("Back lens video - not suitable for SLAM")
        else:
            validation['issues'].append("Unknown lens type - cannot determine suitability")
        
        return validation