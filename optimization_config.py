"""
🚀 OPTIMIZATION CONFIGURATION
Enhanced settings for video upload and stitching performance optimization.
"""

import os
from typing import Dict, Any


class OptimizationConfig:
    """🚀 Configuration class for performance optimizations."""
    
    def __init__(self):
        self.config = self._load_optimization_settings()
    
    def _load_optimization_settings(self) -> Dict[str, Any]:
        """Load optimization settings from environment variables with smart defaults."""
        
        return {
            # 🚀 UPLOAD OPTIMIZATIONS
            'upload': {
                # Enhanced multipart settings
                'max_concurrent_parts': int(os.getenv('UPLOAD_MAX_CONCURRENT_PARTS', '10')),
                'chunk_size_mb': int(os.getenv('UPLOAD_CHUNK_SIZE_MB', '200')),
                'max_retries': int(os.getenv('UPLOAD_MAX_RETRIES', '5')),
                'retry_delay_base': float(os.getenv('UPLOAD_RETRY_DELAY', '1.5')),
                
                # Memory management
                'enable_memory_optimization': os.getenv('UPLOAD_MEMORY_OPT', 'true').lower() == 'true',
                'batch_size': int(os.getenv('UPLOAD_BATCH_SIZE', '3')),
                'ultra_streaming_threshold_gb': float(os.getenv('UPLOAD_ULTRA_THRESHOLD_GB', '5.0')),
                
                # Performance monitoring
                'enable_performance_logging': os.getenv('UPLOAD_PERF_LOG', 'true').lower() == 'true',
                'log_every_nth_part': int(os.getenv('UPLOAD_LOG_FREQUENCY', '5')),
            },
            
            # 🚀 STITCHING OPTIMIZATIONS
            'stitching': {
                # Process management
                'max_concurrent_jobs': int(os.getenv('STITCHING_MAX_JOBS', '2')),
                'cpu_priority': int(os.getenv('STITCHING_PRIORITY', '2')),
                'enable_cpu_affinity': os.getenv('STITCHING_CPU_AFFINITY', 'true').lower() == 'true',
                
                # Memory management
                'enable_memory_monitoring': os.getenv('STITCHING_MEMORY_MON', 'true').lower() == 'true',
                'memory_warning_threshold': float(os.getenv('STITCHING_MEM_WARNING', '80.0')),
                'memory_critical_threshold': float(os.getenv('STITCHING_MEM_CRITICAL', '90.0')),
                
                # Timeout optimization
                'enable_smart_timeout': os.getenv('STITCHING_SMART_TIMEOUT', 'true').lower() == 'true',
                'base_time_per_gb_minutes': int(os.getenv('STITCHING_BASE_TIME_MIN', '30')),
                'timeout_buffer_factor': float(os.getenv('STITCHING_TIMEOUT_BUFFER', '2.0')),
                
                # Quality vs Speed trade-offs
                'skip_advanced_features': os.getenv('STITCHING_SKIP_ADVANCED', 'true').lower() == 'true',
                'enable_fast_preview': os.getenv('STITCHING_FAST_PREVIEW', 'false').lower() == 'true',
                'fast_only_mode': os.getenv('STITCHING_FAST_ONLY', 'false').lower() == 'true',
                
                # Input optimization
                'optimize_inputs': os.getenv('STITCHING_OPTIMIZE_INPUTS', 'false').lower() == 'true',
                'input_optimization_threshold_gb': float(os.getenv('STITCHING_INPUT_OPT_THRESHOLD', '2.0')),
                
                # Output settings
                'default_output_width': int(os.getenv('STITCHING_OUTPUT_WIDTH', '1920')),
                'default_output_height': int(os.getenv('STITCHING_OUTPUT_HEIGHT', '960')),
                'default_bitrate': int(os.getenv('STITCHING_BITRATE', '12000000')),
            },
            
            # 🚀 SYSTEM OPTIMIZATIONS
            'system': {
                # Resource management
                'auto_detect_resources': os.getenv('SYS_AUTO_DETECT', 'true').lower() == 'true',
                'cpu_usage_target': float(os.getenv('SYS_CPU_TARGET', '80.0')),
                'memory_usage_target': float(os.getenv('SYS_MEMORY_TARGET', '70.0')),
                
                # Disk space management
                'min_free_space_gb': float(os.getenv('SYS_MIN_FREE_SPACE', '5.0')),
                'cleanup_temp_files': os.getenv('SYS_CLEANUP_TEMP', 'true').lower() == 'true',
                
                # Monitoring
                'enable_system_monitoring': os.getenv('SYS_MONITORING', 'true').lower() == 'true',
                'monitoring_interval_seconds': int(os.getenv('SYS_MON_INTERVAL', '30')),
            },
            
            # 🚀 DEBUGGING AND LOGGING
            'debug': {
                'enable_detailed_logging': os.getenv('DEBUG_DETAILED_LOG', 'true').lower() == 'true',
                'log_performance_metrics': os.getenv('DEBUG_PERF_METRICS', 'true').lower() == 'true',
                'save_failed_configs': os.getenv('DEBUG_SAVE_FAILED', 'true').lower() == 'true',
                'enable_progress_tracking': os.getenv('DEBUG_PROGRESS_TRACK', 'true').lower() == 'true',
            }
        }
    
    def get_upload_config(self) -> Dict[str, Any]:
        """Get upload optimization configuration."""
        return self.config['upload']
    
    def get_stitching_config(self) -> Dict[str, Any]:
        """Get stitching optimization configuration."""
        return self.config['stitching']
    
    def get_system_config(self) -> Dict[str, Any]:
        """Get system optimization configuration."""
        return self.config['system']
    
    def get_debug_config(self) -> Dict[str, Any]:
        """Get debug configuration."""
        return self.config['debug']
    
    def is_optimization_enabled(self, category: str, setting: str) -> bool:
        """Check if a specific optimization is enabled."""
        return self.config.get(category, {}).get(setting, False)
    
    def get_optimization_value(self, category: str, setting: str, default: Any = None) -> Any:
        """Get a specific optimization value."""
        return self.config.get(category, {}).get(setting, default)
    
    def print_current_config(self):
        """Print current optimization configuration for debugging."""
        print("🚀 CURRENT OPTIMIZATION CONFIGURATION:")
        print("=" * 50)
        
        for category, settings in self.config.items():
            print(f"\n📋 {category.upper()}:")
            for key, value in settings.items():
                print(f"   {key}: {value}")
        
        print("=" * 50)


# Global optimization configuration instance
optimization_config = OptimizationConfig()


def get_optimized_upload_settings() -> Dict[str, Any]:
    """Get optimized upload settings for S3 operations."""
    config = optimization_config.get_upload_config()
    
    return {
        'max_concurrent_parts': min(config['max_concurrent_parts'], 15),  # AWS limit consideration
        'chunk_size_mb': max(5, min(config['chunk_size_mb'], 500)),  # S3 limits
        'enable_ultra_streaming': True,
        'ultra_threshold_gb': config['ultra_streaming_threshold_gb'],
        'memory_optimized': config['enable_memory_optimization'],
        'batch_processing': True,
        'batch_size': config['batch_size']
    }


def get_optimized_stitching_settings() -> Dict[str, Any]:
    """Get optimized stitching settings for video processing."""
    config = optimization_config.get_stitching_config()
    
    return {
        'smart_timeout': config['enable_smart_timeout'],
        'memory_monitoring': config['enable_memory_monitoring'],
        'cpu_affinity': config['enable_cpu_affinity'],
        'skip_advanced': config['skip_advanced_features'],
        'fast_preview': config['enable_fast_preview'],
        'optimize_inputs': config['optimize_inputs'],
        'max_jobs': config['max_concurrent_jobs'],
        'priority': config['cpu_priority']
    }


if __name__ == "__main__":
    # Print configuration for debugging
    optimization_config.print_current_config()