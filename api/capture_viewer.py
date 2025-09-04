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
import settings as settings
router = APIRouter(prefix="/capture-viewer", tags=["capture-viewer"])


@router.get("/{capture_id}/frames")
async def get_360_frames_list(
    capture_id: int,
    page: int = Query(1, description="Page number for pagination"),
    per_page: int = Query(50, description="Frames per page"),
    current_user: dict = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """Get list of all available 360 frame URLs with pagination"""
    user_id = current_user.get('user_id')
    logger.info(f"User {user_id} requesting 360 frames for capture {capture_id}")
    
    try:
        capture = db.query(Capture).filter(Capture.id == capture_id).first()
        if not capture:
            raise HTTPException(status_code=404, detail="Capture not found")
        
        # Check if frames are available
        if not capture.frames_s3_prefix or capture.frame_extraction_status != 'complete':
            return {
                "capture_id": capture_id,
                "frame_extraction_status": getattr(capture, 'frame_extraction_status', 'not_started'),
                "total_frames": 0,
                "frames": [],
                "message": "Frames not yet extracted. Check back later or trigger extraction manually."
            }
        
        # Calculate pagination
        total_frames = capture.frame_count or 0
        start_frame = (page - 1) * per_page + 1
        end_frame = min(start_frame + per_page - 1, total_frames)
        
        # Generate frame URLs for requested page
        frame_urls = []
        base_s3_url = f"https://{settings.s3_bucket}.s3.{settings.aws_region}.amazonaws.com/"
        
        for frame_num in range(start_frame, end_frame + 1):
            frame_filename = f"frame_{frame_num:06d}.jpg"
            frame_s3_key = f"{capture.frames_s3_prefix}{frame_filename}"
            frame_url = f"{base_s3_url}{frame_s3_key}"
            
            # Calculate timestamp (assuming 2 FPS extraction)
            timestamp = (frame_num - 1) * 0.5
            
            frame_urls.append({
                "frame_number": frame_num,
                "url": frame_url,
                "s3_key": frame_s3_key,
                "timestamp": round(timestamp, 2),
                "filename": frame_filename
            })
        
        logger.info(f"Returning {len(frame_urls)} frames for capture {capture_id}, page {page}")
        
        return {
            "capture_id": capture_id,
            "frame_extraction_status": capture.frame_extraction_status,
            "total_frames": total_frames,
            "page": page,
            "per_page": per_page,
            "total_pages": (total_frames + per_page - 1) // per_page,
            "frames": frame_urls,
            "s3_prefix": capture.frames_s3_prefix,
            "extraction_info": {
                "fps": 2,  # Frames extracted at 2 FPS
                "frame_interval_seconds": 0.5
            }
        }
        
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error getting 360 frames for capture {capture_id}: {str(e)}")
        raise HTTPException(status_code=500, detail=f"Failed to get frames: {str(e)}")


@router.get("/{capture_id}/frames/{frame_number}")
async def get_single_360_frame(
    capture_id: int,
    frame_number: int,
    current_user: dict = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """Get specific 360 frame URL and metadata"""
    user_id = current_user.get('user_id')
    logger.info(f"User {user_id} requesting frame {frame_number} for capture {capture_id}")
    
    try:
        capture = db.query(Capture).filter(Capture.id == capture_id).first()
        if not capture:
            raise HTTPException(status_code=404, detail="Capture not found")
        
        # Check if frames are available
        if not capture.frames_s3_prefix or capture.frame_extraction_status != 'complete':
            raise HTTPException(status_code=404, detail="Frames not yet extracted")
        
        # Validate frame number
        total_frames = capture.frame_count or 0
        if frame_number < 1 or frame_number > total_frames:
            raise HTTPException(
                status_code=404, 
                detail=f"Frame {frame_number} not found. Available: 1-{total_frames}"
            )
        
        # Generate frame URL
        frame_filename = f"frame_{frame_number:06d}.jpg"
        frame_s3_key = f"{capture.frames_s3_prefix}{frame_filename}"
        base_s3_url = f"https://{settings.s3_bucket}.s3.{settings.aws_region}.amazonaws.com/"
        frame_url = f"{base_s3_url}{frame_s3_key}"
        
        # Calculate timestamp
        timestamp = (frame_number - 1) * 0.5
        
        logger.info(f"Returning frame {frame_number} URL for capture {capture_id}")
        
        return {
            "capture_id": capture_id,
            "frame_number": frame_number,
            "url": frame_url,
            "s3_key": frame_s3_key,
            "timestamp": round(timestamp, 2),
            "filename": frame_filename,
            "total_frames": total_frames,
            "frame_info": {
                "extracted_at_fps": 2,
                "video_timestamp": timestamp,
                "frame_format": "jpg",
                "extraction_status": capture.frame_extraction_status
            }
        }
        
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error getting frame {frame_number} for capture {capture_id}: {str(e)}")
        raise HTTPException(status_code=500, detail=f"Failed to get frame: {str(e)}")


@router.get("/{capture_id}/frames/by-timestamp/{timestamp}")
async def get_frame_by_timestamp(
    capture_id: int,
    timestamp: float,
    current_user: dict = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """Get 360 frame closest to specific timestamp"""
    user_id = current_user.get('user_id')
    logger.info(f"User {user_id} requesting frame at timestamp {timestamp}s for capture {capture_id}")
    
    try:
        capture = db.query(Capture).filter(Capture.id == capture_id).first()
        if not capture:
            raise HTTPException(status_code=404, detail="Capture not found")
        
        # Check if frames are available
        if not capture.frames_s3_prefix or capture.frame_extraction_status != 'complete':
            raise HTTPException(status_code=404, detail="Frames not yet extracted")
        
        # Calculate closest frame number (2 FPS extraction = 0.5s per frame)
        frame_number = max(1, min(round(timestamp / 0.5) + 1, capture.frame_count))
        
        # Generate frame URL
        frame_filename = f"frame_{frame_number:06d}.jpg"
        frame_s3_key = f"{capture.frames_s3_prefix}{frame_filename}"
        base_s3_url = f"https://{settings.s3_bucket}.s3.{settings.aws_region}.amazonaws.com/"
        frame_url = f"{base_s3_url}{frame_s3_key}"
        
        # Calculate actual frame timestamp
        actual_timestamp = (frame_number - 1) * 0.5
        
        return {
            "capture_id": capture_id,
            "requested_timestamp": timestamp,
            "actual_timestamp": actual_timestamp,
            "frame_number": frame_number,
            "url": frame_url,
            "s3_key": frame_s3_key,
            "filename": frame_filename,
            "time_difference": abs(timestamp - actual_timestamp)
        }
        
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error getting frame by timestamp {timestamp} for capture {capture_id}: {str(e)}")
        raise HTTPException(status_code=500, detail=f"Failed to get frame by timestamp: {str(e)}")


@router.get("/{capture_id}/frames/range")
async def get_frames_range(
    capture_id: int,
    start_frame: int = Query(1, description="Start frame number"),
    end_frame: int = Query(10, description="End frame number"),
    current_user: dict = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """Get range of 360 frames"""
    user_id = current_user.get('user_id')
    logger.info(f"User {user_id} requesting frames {start_frame}-{end_frame} for capture {capture_id}")
    
    try:
        capture = db.query(Capture).filter(Capture.id == capture_id).first()
        if not capture:
            raise HTTPException(status_code=404, detail="Capture not found")
        
        # Check if frames are available
        if not capture.frames_s3_prefix or capture.frame_extraction_status != 'complete':
            raise HTTPException(status_code=404, detail="Frames not yet extracted")
        
        total_frames = capture.frame_count or 0
        
        # Validate range
        start_frame = max(1, start_frame)
        end_frame = min(end_frame, total_frames)
        
        if start_frame > end_frame:
            raise HTTPException(status_code=400, detail="Invalid frame range")
        
        # Limit range size to prevent too large responses
        max_range = 100
        if (end_frame - start_frame + 1) > max_range:
            raise HTTPException(status_code=400, detail=f"Range too large. Maximum {max_range} frames per request")
        
        # Generate frame URLs
        frame_urls = []
        base_s3_url = f"https://{settings.s3_bucket}.s3.{settings.aws_region}.amazonaws.com/"
        
        for frame_num in range(start_frame, end_frame + 1):
            frame_filename = f"frame_{frame_num:06d}.jpg"
            frame_s3_key = f"{capture.frames_s3_prefix}{frame_filename}"
            frame_url = f"{base_s3_url}{frame_s3_key}"
            timestamp = (frame_num - 1) * 0.5
            
            frame_urls.append({
                "frame_number": frame_num,
                "url": frame_url,
                "s3_key": frame_s3_key,
                "timestamp": round(timestamp, 2),
                "filename": frame_filename
            })
        
        return {
            "capture_id": capture_id,
            "start_frame": start_frame,
            "end_frame": end_frame,
            "total_frames_in_range": len(frame_urls),
            "total_frames_available": total_frames,
            "frames": frame_urls
        }
        
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error getting frames range for capture {capture_id}: {str(e)}")
        raise HTTPException(status_code=500, detail=f"Failed to get frames range: {str(e)}")

