# utils/insta360_processor.py - Updated with factory pattern
import platform
from typing import Union

from .processors.base_insta360_processor import BaseInsta360Processor, progress_monitor
from .processors.windows_insta360_processor import WindowsInsta360Processor
from .processors.linux_insta360_processor import LinuxInsta360Processor
from .logger import logger

class Insta360ProcessorFactory:
    """
    Factory class to create the appropriate Insta360 processor based on the current OS.
    This provides a clean interface and maintains backward compatibility.
    """
    
    @staticmethod
    def create_processor() -> BaseInsta360Processor:
        """
        Create and return the appropriate processor for the current OS.
        
        Returns:
            BaseInsta360Processor: OS-specific processor instance
        """
        current_os = platform.system().lower()
        
        if current_os == "windows":
            logger.info("Creating Windows Insta360 Processor")
            return WindowsInsta360Processor()
        elif current_os == "linux":
            logger.info("Creating Linux Insta360 Processor")
            return LinuxInsta360Processor()
        else:
            logger.warning(f"Unsupported OS: {current_os}, defaulting to Linux processor")
            return LinuxInsta360Processor()
    
    @staticmethod
    def get_supported_platforms() -> list:
        """Get list of supported platforms."""
        return ["windows", "linux"]
    
    @staticmethod
    def is_platform_supported(platform_name: str) -> bool:
        """Check if a platform is supported."""
        return platform_name.lower() in Insta360ProcessorFactory.get_supported_platforms()

# Create global instance using factory pattern
insta360_processor = Insta360ProcessorFactory.create_processor()

# Export commonly used functions and classes for backward compatibility
__all__ = [
    'insta360_processor',
    'progress_monitor',
    'Insta360ProcessorFactory',
    'BaseInsta360Processor',
    'WindowsInsta360Processor',
    'LinuxInsta360Processor'
]