# utils/processors/__init__.py
"""
Insta360 processors package for handling OS-specific video processing.
"""

import sys
import os

# Add project root to Python path
project_root = os.path.dirname(os.path.dirname(os.path.dirname(__file__)))
if project_root not in sys.path:
    sys.path.insert(0, project_root)

# Import after path fix
from .base_insta360_processor import BaseInsta360Processor, ProgressMonitor, progress_monitor
from .windows_insta360_processor import WindowsInsta360Processor
from .linux_insta360_processor import LinuxInsta360Processor

__all__ = [
    'BaseInsta360Processor',
    'ProgressMonitor', 
    'progress_monitor',
    'WindowsInsta360Processor',
    'LinuxInsta360Processor'
]