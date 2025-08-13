#!/usr/bin/env python3
"""
Test script to demonstrate real-time progress tracking
"""

import asyncio
import time
from utils.insta360_processor import progress_monitor

async def test_progress_tracking():
    """Test the real-time progress tracking"""
    print("🧪 Testing Real-time Progress Tracking")
    print("=" * 50)
    
    # Simulate progress updates
    test_capture_id = 999  # Test ID
    
    for progress in range(0, 101, 5):  # 0, 5, 10, 15, ..., 100
        await progress_monitor.update_capture_progress(test_capture_id, progress, "processing")
        print(f"📊 Progress Update: {progress}%")
        await asyncio.sleep(0.5)  # Simulate real-time updates
    
    print("✅ Progress tracking test completed!")

if __name__ == "__main__":
    asyncio.run(test_progress_tracking()) 