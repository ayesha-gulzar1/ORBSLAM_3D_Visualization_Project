# Add these endpoints to your slam.py or create a new capture_viewer.py file

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session
from typing import List, Optional, Dict, Any
import json
from datetime import datetime, timezone
from database import get_db
from tables import Capture, FloorPlan, ProjectFile, StitchedVideo
from utils.auth_helpers import get_current_user
from utils.logger import logger
import math

router = APIRouter(prefix="/capture-viewer", tags=["capture-viewer"])

@router.get("/{capture_id}/viewer-data")
async def get_capture_viewer_data(
    capture_id: int,
    include_frames: bool = Query(True, description="Include 360 frame timestamps"),
    frame_interval: float = Query(0.5, description="Frame interval in seconds"),
    current_user: dict = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """
    Get comprehensive data for 360 capture viewer including trajectory, video, and floor plan.
    This endpoint provides everything needed to render an interactive capture view.
    """
    user_id = current_user.get('user_id')
    logger.info(f"User {user_id} requesting viewer data for capture {capture_id}")
    
    try:
        # Get capture with all related data
        capture = db.query(Capture).filter(Capture.id == capture_id).first()
        if not capture:
            raise HTTPException(status_code=404, detail="Capture not found")
        
        # Get floor plan data if available
        floor_plan_data = None
        if capture.floor_plan_id:
            floor_plan = db.query(FloorPlan).filter(FloorPlan.id == capture.floor_plan_id).first()
            if floor_plan:
                floor_plan_data = {
                    "id": floor_plan.id,
                    "name": floor_plan.name,
                    "s3_url": floor_plan.s3_url,
                    "width_pixels": floor_plan.width_pixels,
                    "height_pixels": floor_plan.height_pixels
                }
        
        # Get stitched video data
        stitched_video = db.query(StitchedVideo).filter(
            StitchedVideo.capture_id == capture_id,
            StitchedVideo.is_active == True
        ).first()
        
        video_data = None
        if stitched_video:
            video_data = {
                "id": stitched_video.id,
                "s3_url": stitched_video.s3_url,
                "file_name": stitched_video.file_name,
                "duration_seconds": stitched_video.duration_seconds,
                "resolution_width": stitched_video.resolution_width,
                "resolution_height": stitched_video.resolution_height,
                "thumbnail_s3_url": stitched_video.thumbnail_s3_url
            }
        
        # Parse trajectory data
        trajectory_data = None
        floor_plan_trajectory = None
        
        if capture.orbslam_trajectory:
            trajectory_data = json.loads(capture.orbslam_trajectory)
        
        if capture.orbslam_floor_plan_trajectory:
            floor_plan_trajectory = json.loads(capture.orbslam_floor_plan_trajectory)
        
        # Generate frame synchronization data if requested
        frame_sync_data = None
        if include_frames and video_data and trajectory_data:
            frame_sync_data = _generate_frame_sync_data(
                trajectory_data, 
                video_data.get("duration_seconds", 0), 
                frame_interval
            )
        
        # Prepare viewer configuration
        viewer_config = {
            "capture_id": capture_id,
            "capture_name": capture.name,
            "viewer_type": "360_trajectory",
            "has_trajectory": trajectory_data is not None,
            "has_video": video_data is not None,
            "has_floor_plan": floor_plan_data is not None,
            "is_ready": all([trajectory_data, video_data])
        }
        
        # Calibration data for coordinate transformation
        calibration_data = None
        if capture.scale_pixels_per_meter:
            calibration_data = {
                "start_point": {
                    "x": capture.start_point_x,
                    "y": capture.start_point_y
                },
                "scale_pixels_per_meter": capture.scale_pixels_per_meter,
                "rotation_degrees_offset": capture.rotation_degrees_offset or 0
            }
        
        logger.info(f"Viewer data prepared for capture {capture_id}")
        
        return {
            "viewer_config": viewer_config,
            "capture_info": {
                "id": capture_id,
                "name": capture.name,
                "description": capture.description,
                "capture_date": capture.capture_date.isoformat() if capture.capture_date else None,
                "status": capture.status
            },
            "video": video_data,
            "floor_plan": floor_plan_data,
            "trajectory": {
                "raw": trajectory_data,
                "floor_plan_mapped": floor_plan_trajectory,
                "keyframes_count": capture.orbslam_keyframes,
                "processing_time": capture.orbslam_processing_time
            },
            "calibration": calibration_data,
            "frame_synchronization": frame_sync_data,
            "viewer_instructions": {
                "usage": "Use this data to render 360 video with trajectory overlay",
                "video_playback": "Stream video from video.s3_url",
                "trajectory_overlay": "Draw trajectory on floor plan using floor_plan_mapped data",
                "frame_sync": "Use frame_synchronization to align video frames with trajectory points"
            }
        }
        
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error preparing viewer data for capture {capture_id}: {str(e)}")
        raise HTTPException(status_code=500, detail=f"Failed to prepare viewer data: {str(e)}")


@router.get("/{capture_id}/viewer-config")
async def get_viewer_configuration(
    capture_id: int,
    current_user: dict = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """Get optimized configuration for initializing the capture viewer."""
    
    capture = db.query(Capture).filter(Capture.id == capture_id).first()
    if not capture:
        raise HTTPException(status_code=404, detail="Capture not found")
    
    # Check readiness
    has_trajectory = capture.orbslam_status == 'completed' and capture.orbslam_trajectory is not None
    has_video = db.query(StitchedVideo).filter(
        StitchedVideo.capture_id == capture_id,
        StitchedVideo.is_active == True
    ).first() is not None
    
    viewer_ready = has_trajectory and has_video
    
    config = {
        "capture_id": capture_id,
        "viewer_ready": viewer_ready,
        "components_available": {
            "360_video": has_video,
            "trajectory": has_trajectory,
            "floor_plan": capture.floor_plan_id is not None,
            "calibration": capture.scale_pixels_per_meter is not None
        },
        "viewer_settings": {
            "default_fov": 90,
            "enable_gyroscope": True,
            "enable_touch_controls": True,
            "show_trajectory_overlay": True,
            "show_minimap": capture.floor_plan_id is not None,
            "auto_play": False
        },
        "loading_priority": [
            "floor_plan",
            "trajectory_data", 
            "video_metadata",
            "video_stream"
        ]
    }
    
    if not viewer_ready:
        config["missing_components"] = []
        if not has_trajectory:
            config["missing_components"].append("ORB-SLAM trajectory")
        if not has_video:
            config["missing_components"].append("360 stitched video")
    
    return config


@router.get("/{capture_id}/trajectory-frames")
async def get_trajectory_frame_mapping(
    capture_id: int,
    frame_rate: float = Query(30.0, description="Target frame rate for mapping"),
    simplification_factor: float = Query(1.0, description="Trajectory simplification (1.0 = no simplification)"),
    current_user: dict = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """
    Get trajectory points synchronized with video frame timestamps.
    This creates a mapping between trajectory positions and video frames.
    """
    
    capture = db.query(Capture).filter(Capture.id == capture_id).first()
    if not capture or not capture.orbslam_trajectory:
        raise HTTPException(status_code=404, detail="Trajectory data not found")
    
    trajectory_data = json.loads(capture.orbslam_trajectory)
    
    # Get video duration
    video_duration = 0
    stitched_video = db.query(StitchedVideo).filter(
        StitchedVideo.capture_id == capture_id,
        StitchedVideo.is_active == True
    ).first()
    
    if stitched_video and stitched_video.duration_seconds:
        video_duration = stitched_video.duration_seconds
    
    # Create frame-trajectory mapping
    frame_mapping = _create_trajectory_frame_mapping(
        trajectory_data, 
        video_duration, 
        frame_rate, 
        simplification_factor
    )
    
    return {
        "capture_id": capture_id,
        "video_duration_seconds": video_duration,
        "total_frames": len(frame_mapping),
        "frame_rate": frame_rate,
        "trajectory_points": len(trajectory_data.get('camera_trajectory', [])),
        "frame_trajectory_mapping": frame_mapping,
        "usage": {
            "description": "Use frame_trajectory_mapping to sync video playback with trajectory visualization",
            "format": "Each entry contains timestamp, frame_number, and corresponding trajectory position"
        }
    }


@router.get("/{capture_id}/interactive-hotspots")
async def get_interactive_hotspots(
    capture_id: int,
    hotspot_interval: float = Query(5.0, description="Interval between hotspots in seconds"),
    current_user: dict = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """
    Generate interactive hotspots along the trajectory for navigation.
    These can be used as clickable points for jumping to specific locations.
    """
    
    capture = db.query(Capture).filter(Capture.id == capture_id).first()
    if not capture:
        raise HTTPException(status_code=404, detail="Capture not found")
    
    hotspots = []
    
    # Get trajectory data
    if capture.orbslam_floor_plan_trajectory:
        floor_plan_data = json.loads(capture.orbslam_floor_plan_trajectory)
        trajectory_points = floor_plan_data.get("trajectory", {}).get("visualization_data", {}).get("full_path", [])
        
        # Get video duration for time-based hotspots
        video_duration = 0
        stitched_video = db.query(StitchedVideo).filter(
            StitchedVideo.capture_id == capture_id,
            StitchedVideo.is_active == True
        ).first()
        
        if stitched_video:
            video_duration = stitched_video.duration_seconds or 0
        
        # Generate hotspots at regular intervals
        if trajectory_points and video_duration > 0:
            hotspot_count = max(1, int(video_duration / hotspot_interval))
            
            for i in range(hotspot_count):
                timestamp = (i / (hotspot_count - 1)) * video_duration if hotspot_count > 1 else 0
                
                # Find closest trajectory point
                point_index = int((i / (hotspot_count - 1)) * (len(trajectory_points) - 1)) if len(trajectory_points) > 1 else 0
                point_index = min(point_index, len(trajectory_points) - 1)
                
                if point_index < len(trajectory_points):
                    trajectory_point = trajectory_points[point_index]
                    
                    hotspot = {
                        "id": f"hotspot_{i}",
                        "timestamp": round(timestamp, 2),
                        "position": {
                            "floor_plan_x": trajectory_point.get("x", 0),
                            "floor_plan_y": trajectory_point.get("y", 0)
                        },
                        "trajectory_index": point_index,
                        "title": f"Position {i + 1}",
                        "description": f"Capture position at {timestamp:.1f}s"
                    }
                    hotspots.append(hotspot)
    
    return {
        "capture_id": capture_id,
        "hotspot_interval_seconds": hotspot_interval,
        "total_hotspots": len(hotspots),
        "hotspots": hotspots,
        "usage": {
            "description": "Use hotspots for interactive navigation in the viewer",
            "interaction": "Click hotspot to jump to specific timestamp and trajectory position"
        }
    }


@router.post("/{capture_id}/viewer-session")
async def create_viewer_session(
    capture_id: int,
    session_config: Dict[str, Any],
    current_user: dict = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """
    Create a viewer session with custom configuration.
    This can be used to save viewer preferences and resume sessions.
    """
    
    capture = db.query(Capture).filter(Capture.id == capture_id).first()
    if not capture:
        raise HTTPException(status_code=404, detail="Capture not found")
    
    user_id = current_user.get('user_id')
    session_id = f"{capture_id}_{user_id}_{int(datetime.now().timestamp())}"
    
    # Default session configuration
    default_config = {
        "viewer_mode": "360_trajectory",
        "playback_speed": 1.0,
        "show_trajectory": True,
        "show_floor_plan": True,
        "camera_position": {"x": 0, "y": 0, "z": 0},
        "camera_rotation": {"x": 0, "y": 0, "z": 0},
        "current_timestamp": 0,
        "quality_settings": "auto"
    }
    
    # Merge with user configuration
    final_config = {**default_config, **session_config}
    
    return {
        "session_id": session_id,
        "capture_id": capture_id,
        "user_id": user_id,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "session_config": final_config,
        "expires_at": (datetime.now(timezone.utc).timestamp() + 86400),  # 24 hours
        "viewer_url": f"/viewer/{session_id}",
        "usage": {
            "description": "Use session_id to restore viewer state",
            "restoration": "Pass session_id when initializing viewer to restore settings"
        }
    }


# ============ HELPER FUNCTIONS ============

def _generate_frame_sync_data(trajectory_data: dict, video_duration: float, frame_interval: float) -> list:
    """Generate synchronization data between video frames and trajectory points."""
    
    if not trajectory_data or video_duration <= 0:
        return []
    
    camera_trajectory = trajectory_data.get('camera_trajectory', [])
    if not camera_trajectory:
        return []
    
    frame_sync = []
    current_time = 0
    frame_number = 0
    
    while current_time <= video_duration:
        # Calculate corresponding trajectory index
        trajectory_progress = current_time / video_duration
        trajectory_index = int(trajectory_progress * (len(camera_trajectory) - 1))
        trajectory_index = min(trajectory_index, len(camera_trajectory) - 1)
        
        if trajectory_index < len(camera_trajectory):
            trajectory_point = camera_trajectory[trajectory_index]
            
            frame_sync.append({
                "frame_number": frame_number,
                "timestamp": round(current_time, 3),
                "trajectory_index": trajectory_index,
                "position": {
                    "x": trajectory_point.get('x', 0),
                    "y": trajectory_point.get('y', 0),
                    "z": trajectory_point.get('z', 0)
                },
                "rotation": trajectory_point.get('rotation', {})
            })
        
        current_time += frame_interval
        frame_number += 1
    
    return frame_sync


def _create_trajectory_frame_mapping(trajectory_data: dict, video_duration: float, frame_rate: float, simplification: float) -> list:
    """Create optimized mapping between trajectory points and video frames."""
    
    if not trajectory_data or video_duration <= 0:
        return []
    
    camera_trajectory = trajectory_data.get('camera_trajectory', [])
    if not camera_trajectory:
        return []
    
    total_frames = int(video_duration * frame_rate)
    frame_mapping = []
    
    # Apply simplification factor
    step_size = max(1, int(1 / simplification))
    
    for frame_num in range(0, total_frames, step_size):
        timestamp = frame_num / frame_rate
        
        # Find corresponding trajectory point
        trajectory_progress = timestamp / video_duration
        trajectory_index = int(trajectory_progress * (len(camera_trajectory) - 1))
        trajectory_index = min(trajectory_index, len(camera_trajectory) - 1)
        
        if trajectory_index < len(camera_trajectory):
            point = camera_trajectory[trajectory_index]
            
            frame_mapping.append({
                "frame_number": frame_num,
                "timestamp": round(timestamp, 3),
                "trajectory_index": trajectory_index,
                "world_position": {
                    "x": point.get('x', 0),
                    "y": point.get('y', 0), 
                    "z": point.get('z', 0)
                },
                "camera_orientation": point.get('rotation', {}),
                "keyframe": point.get('is_keyframe', False)
            })
    
    return frame_mapping