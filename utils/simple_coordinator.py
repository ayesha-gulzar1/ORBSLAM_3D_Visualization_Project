import asyncio
from datetime import datetime, timezone
from database import get_db
from tables import Capture
from utils.logger import logger

async def wait_for_both_processes_simple(capture_id: int, max_wait_minutes: int = 240):
    """
    Simple function that waits for both SLAM and stitching to complete.
    Returns True when both are done, False on timeout/error.
    """
    
    logger.info(f"COORDINATOR: Starting to wait for both processes to complete for capture {capture_id}")
    
    check_interval = 30  # seconds - check every 30 seconds
    max_checks = (max_wait_minutes * 60) // check_interval
    
    for check in range(max_checks):
        try:
            db = next(get_db())
            capture = db.query(Capture).filter(Capture.id == capture_id).first()
            
            if not capture:
                logger.error(f"COORDINATOR: Capture {capture_id} not found")
                db.close()
                return False
            
            # Check current statuses
            slam_status = getattr(capture, 'orbslam_status', 'pending') or 'pending'
            stitching_status = getattr(capture, 'stitching_status', 'pending') or 'pending'
            
            # Check completion
            slam_complete = slam_status in ['completed', 'skipped']
            stitching_complete = stitching_status in ['complete', 'completed']
            
            # Check for failures
            slam_failed = slam_status == 'failed'
            stitching_failed = stitching_status == 'failed'
            
            if slam_failed or stitching_failed:
                logger.error(f"COORDINATOR: Process failed for capture {capture_id} - SLAM: {slam_status}, Stitching: {stitching_status}")
                db.close()
                return False
            
            # Check if both complete
            if slam_complete and stitching_complete:
                logger.info(f"COORDINATOR: BOTH COMPLETE for capture {capture_id} - SLAM: {slam_status}, Stitching: {stitching_status}")
                db.close()
                return True
            
            # Log progress every 5 minutes
            if check % 10 == 0 and check > 0:  # Every 10 checks (5 minutes)
                elapsed = (check * check_interval) / 60
                logger.info(f"COORDINATOR: Still waiting for capture {capture_id} - "
                          f"SLAM: {slam_status}, Stitching: {stitching_status} "
                          f"({elapsed:.1f}min elapsed)")
            
            db.close()
            
        except Exception as e:
            logger.error(f"COORDINATOR: Error checking processes for capture {capture_id}: {str(e)}")
            try:
                if 'db' in locals():
                    db.close()
            except:
                pass
            return False
        
        # Wait before next check
        await asyncio.sleep(check_interval)
    
    logger.error(f"COORDINATOR: TIMEOUT waiting for processes to complete for capture {capture_id} after {max_wait_minutes} minutes")
    return False

async def wait_and_proceed_simple(capture_id: int):
    """Background task that waits for both processes and then proceeds with next steps"""
    
    try:
        logger.info(f"COORDINATOR: Background coordination started for capture {capture_id}")
        
        # Wait for both processes
        success = await wait_for_both_processes_simple(capture_id, max_wait_minutes=240)
        
        if success:
            logger.info(f"COORDINATOR: SUCCESS! Proceeding with next steps for capture {capture_id}")
            await handle_both_complete_simple(capture_id)
        else:
            logger.error(f"COORDINATOR: FAILED coordination for capture {capture_id}")
            await handle_coordination_failure(capture_id)
            
    except Exception as e:
        logger.error(f"COORDINATOR: Error in coordination for capture {capture_id}: {str(e)}")
        await handle_coordination_failure(capture_id)

async def handle_both_complete_simple(capture_id: int):
    """What to do when both processes are complete - ADD YOUR NEXT STEPS HERE"""
    
    db = None
    try:
        db = next(get_db())
        capture = db.query(Capture).filter(Capture.id == capture_id).first()
        
        if not capture:
            logger.error(f"COORDINATOR: Capture {capture_id} not found for final processing")
            return
        
        logger.info(f"COORDINATOR: Starting final processing for capture {capture_id}")
        
        # Update status to indicate both processes complete
        capture.status = 'both_processes_complete'  # You can change this to whatever status you want
        
        # Add timestamp
        if not hasattr(capture, 'both_processes_completed_at'):
            # If you haven't added this field to your DB, just use a comment or log
            logger.info(f"COORDINATOR: Both processes completed at {datetime.now(timezone.utc)}")
        else:
            capture.both_processes_completed_at = datetime.now(timezone.utc)
        
        db.commit()
        
        logger.info(f"COORDINATOR: FINAL PROCESSING COMPLETE for capture {capture_id}")
        logger.info(f"COORDINATOR: Capture {capture_id} is now ready for Progress Tracking Dashboard!")
        
        # TODO: ADD YOUR SPECIFIC NEXT STEPS HERE:
        # Examples:
        # 1. Generate final trajectory files for visualization
        # 2. Create thumbnail images
        # 3. Send webhook notifications
        # 4. Trigger additional processing
        # 5. Update capture status to 'ready_for_comparison'
        # 6. Generate preview data for dashboard
        
        # For now, let's update to ready for comparison (your MVP goal)
        capture.status = 'ready_for_comparison'
        db.commit()
        
        logger.info(f"COORDINATOR: Capture {capture_id} status updated to 'ready_for_comparison'")
        
    except Exception as e:
        logger.error(f"COORDINATOR: Error in final processing for capture {capture_id}: {str(e)}")
        # Update capture with error status if possible
        try:
            if capture and db:
                capture.status = 'final_processing_failed'
                db.commit()
        except:
            pass
    finally:
        if db:
            db.close()

async def handle_coordination_failure(capture_id: int):
    """Handle coordination failure"""
    
    db = None
    try:
        db = next(get_db())
        capture = db.query(Capture).filter(Capture.id == capture_id).first()
        
        if capture:
            capture.status = 'coordination_failed'
            db.commit()
            
        logger.error(f"COORDINATOR: Coordination failed for capture {capture_id}, status updated")
        
    except Exception as e:
        logger.error(f"COORDINATOR: Error updating failure status for capture {capture_id}: {str(e)}")
    finally:
        if db:
            db.close()

def get_coordination_status_simple(capture_id: int) -> dict:
    """Get current coordination status for a capture"""
    
    db = None
    try:
        db = next(get_db())
        capture = db.query(Capture).filter(Capture.id == capture_id).first()
        
        if not capture:
            return {"error": "Capture not found"}
        
        # Check current statuses
        slam_status = getattr(capture, 'orbslam_status', 'pending') or 'pending'
        stitching_status = getattr(capture, 'stitching_status', 'pending') or 'pending'
        
        # Calculate completion
        slam_complete = slam_status in ['completed', 'skipped']
        stitching_complete = stitching_status in ['complete', 'completed']
        both_complete = slam_complete and stitching_complete
        
        # Get progress
        slam_progress = getattr(capture, 'orbslam_progress', 0) or 0
        stitching_progress = getattr(capture, 'stitching_progress', 0) or 0
        
        return {
            "capture_id": capture_id,
            "both_processes_complete": both_complete,
            "overall_status": capture.status,
            "slam_process": {
                "status": slam_status,
                "complete": slam_complete,
                "progress": slam_progress
            },
            "stitching_process": {
                "status": stitching_status,
                "complete": stitching_complete,
                "progress": stitching_progress
            },
            "ready_for_comparison": capture.status == 'ready_for_comparison'
        }
        
    except Exception as e:
        logger.error(f"Error getting coordination status for capture {capture_id}: {str(e)}")
        return {"error": str(e)}
    finally:
        if db:
            db.close()