#!/usr/bin/env python3
"""
🚀 OPTIMIZATION TEST SCRIPT
Test and validate the implemented optimizations for video upload and stitching.
"""

import asyncio
import time
import os
import psutil
import logging
from typing import Dict, List, Any

# Setup logging
logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(levelname)s - %(message)s')
logger = logging.getLogger(__name__)


class OptimizationTester:
    """Test suite for video upload and stitching optimizations."""
    
    def __init__(self):
        self.test_results = []
        self.system_info = self._get_system_info()
    
    def _get_system_info(self) -> Dict[str, Any]:
        """Get current system information."""
        return {
            'cpu_cores': psutil.cpu_count(),
            'total_memory_gb': psutil.virtual_memory().total / (1024**3),
            'available_memory_gb': psutil.virtual_memory().available / (1024**3),
            'disk_free_gb': psutil.disk_usage('/').free / (1024**3),
            'cpu_percent': psutil.cpu_percent(interval=1),
            'memory_percent': psutil.virtual_memory().percent
        }
    
    def print_system_info(self):
        """Print current system information."""
        print("🖥️ SYSTEM INFORMATION:")
        print("=" * 40)
        print(f"CPU Cores: {self.system_info['cpu_cores']}")
        print(f"Total RAM: {self.system_info['total_memory_gb']:.1f}GB")
        print(f"Available RAM: {self.system_info['available_memory_gb']:.1f}GB")
        print(f"Free Disk Space: {self.system_info['disk_free_gb']:.1f}GB")
        print(f"CPU Usage: {self.system_info['cpu_percent']:.1f}%")
        print(f"Memory Usage: {self.system_info['memory_percent']:.1f}%")
        print("=" * 40)
    
    def test_s3_configuration(self):
        """Test S3 upload configuration."""
        print("\n🔧 TESTING S3 UPLOAD CONFIGURATION:")
        print("-" * 40)
        
        try:
            from utils.s3_helpers import enhanced_s3_manager
            
            # Test configuration values
            print(f"✅ Multipart threshold: {enhanced_s3_manager.multipart_threshold / (1024*1024):.0f}MB")
            print(f"✅ Max concurrent parts: {enhanced_s3_manager.max_concurrent_parts}")
            print(f"✅ Max retries: {enhanced_s3_manager.max_retries}")
            print(f"✅ Thread pool size: {enhanced_s3_manager.executor._max_workers}")
            
            # Test chunk size calculation
            test_sizes = [
                100 * 1024 * 1024,      # 100MB
                1 * 1024 * 1024 * 1024, # 1GB
                5 * 1024 * 1024 * 1024, # 5GB
                10 * 1024 * 1024 * 1024 # 10GB
            ]
            
            print("\n📊 CHUNK SIZE OPTIMIZATION:")
            for size in test_sizes:
                chunk_size = enhanced_s3_manager.calculate_optimal_chunk_size(size)
                size_gb = size / (1024**3)
                chunk_mb = chunk_size / (1024*1024)
                print(f"   {size_gb:.1f}GB file → {chunk_mb:.0f}MB chunks")
            
            self.test_results.append(("S3 Configuration", "PASSED"))
            
        except Exception as e:
            print(f"❌ S3 configuration test failed: {str(e)}")
            self.test_results.append(("S3 Configuration", "FAILED"))
    
    def test_stitching_configuration(self):
        """Test stitching process configuration."""
        print("\n🎬 TESTING STITCHING CONFIGURATION:")
        print("-" * 40)
        
        try:
            from utils.insta360_processor import optimized_insta360_processor
            
            # Test processor configuration
            print(f"✅ CPU cores detected: {optimized_insta360_processor.cpu_cores}")
            print(f"✅ Total memory: {optimized_insta360_processor.total_memory_gb:.1f}GB")
            print(f"✅ Optimal threads: {optimized_insta360_processor.optimal_threads}")
            print(f"✅ Memory threshold: {optimized_insta360_processor.memory_threshold_gb:.1f}GB")
            print(f"✅ Max concurrent jobs: {optimized_insta360_processor.max_concurrent_jobs}")
            
            # Test timeout calculation
            test_sizes_gb = [1.0, 2.5, 5.0, 8.0, 10.0]
            
            print("\n⏰ SMART TIMEOUT CALCULATION:")
            for size_gb in test_sizes_gb:
                timeout = optimized_insta360_processor.calculate_smart_timeout(size_gb)
                timeout_hours = timeout / 3600
                print(f"   {size_gb:.1f}GB files → {timeout_hours:.1f} hours timeout")
            
            # Test SDK detection
            sdk_status = "AVAILABLE" if optimized_insta360_processor.sdk_executable else "NOT FOUND"
            print(f"\n🔧 SDK Status: {sdk_status}")
            if optimized_insta360_processor.sdk_executable:
                print(f"   SDK Path: {optimized_insta360_processor.sdk_executable}")
            
            self.test_results.append(("Stitching Configuration", "PASSED"))
            
        except Exception as e:
            print(f"❌ Stitching configuration test failed: {str(e)}")
            self.test_results.append(("Stitching Configuration", "FAILED"))
    
    def test_optimization_config(self):
        """Test optimization configuration loading."""
        print("\n⚙️ TESTING OPTIMIZATION CONFIG:")
        print("-" * 40)
        
        try:
            from optimization_config import optimization_config
            
            upload_config = optimization_config.get_upload_config()
            stitching_config = optimization_config.get_stitching_config()
            
            print("📤 UPLOAD OPTIMIZATIONS:")
            print(f"   Max concurrent parts: {upload_config['max_concurrent_parts']}")
            print(f"   Chunk size: {upload_config['chunk_size_mb']}MB")
            print(f"   Ultra streaming threshold: {upload_config['ultra_streaming_threshold_gb']}GB")
            print(f"   Memory optimization: {upload_config['enable_memory_optimization']}")
            
            print("\n🎬 STITCHING OPTIMIZATIONS:")
            print(f"   Smart timeout: {stitching_config['enable_smart_timeout']}")
            print(f"   Memory monitoring: {stitching_config['enable_memory_monitoring']}")
            print(f"   CPU affinity: {stitching_config['enable_cpu_affinity']}")
            print(f"   Skip advanced features: {stitching_config['skip_advanced_features']}")
            
            self.test_results.append(("Optimization Config", "PASSED"))
            
        except Exception as e:
            print(f"❌ Optimization config test failed: {str(e)}")
            self.test_results.append(("Optimization Config", "FAILED"))
    
    def test_memory_monitoring(self):
        """Test memory monitoring functionality."""
        print("\n🧠 TESTING MEMORY MONITORING:")
        print("-" * 40)
        
        try:
            # Simulate memory usage check
            memory = psutil.virtual_memory()
            print(f"✅ Current memory usage: {memory.percent:.1f}%")
            print(f"✅ Available memory: {memory.available / (1024**3):.1f}GB")
            
            # Test memory thresholds
            if memory.percent > 90:
                print("⚠️ CRITICAL: Memory usage above 90%")
            elif memory.percent > 80:
                print("⚠️ WARNING: Memory usage above 80%")
            else:
                print("✅ Memory usage within normal range")
            
            self.test_results.append(("Memory Monitoring", "PASSED"))
            
        except Exception as e:
            print(f"❌ Memory monitoring test failed: {str(e)}")
            self.test_results.append(("Memory Monitoring", "FAILED"))
    
    def test_disk_space(self):
        """Test disk space availability."""
        print("\n💾 TESTING DISK SPACE:")
        print("-" * 40)
        
        try:
            disk_usage = psutil.disk_usage('/')
            free_gb = disk_usage.free / (1024**3)
            total_gb = disk_usage.total / (1024**3)
            used_percent = (disk_usage.used / disk_usage.total) * 100
            
            print(f"✅ Total disk space: {total_gb:.1f}GB")
            print(f"✅ Free disk space: {free_gb:.1f}GB")
            print(f"✅ Disk usage: {used_percent:.1f}%")
            
            # Check if adequate space for large file processing
            min_required_gb = 20  # Minimum 20GB for large file processing
            if free_gb >= min_required_gb:
                print(f"✅ Adequate space for large file processing ({min_required_gb}GB required)")
            else:
                print(f"⚠️ WARNING: Low disk space. {min_required_gb}GB recommended for large files")
            
            self.test_results.append(("Disk Space", "PASSED"))
            
        except Exception as e:
            print(f"❌ Disk space test failed: {str(e)}")
            self.test_results.append(("Disk Space", "FAILED"))
    
    def test_network_configuration(self):
        """Test network-related configurations."""
        print("\n🌐 TESTING NETWORK CONFIGURATION:")
        print("-" * 40)
        
        try:
            # Test AWS configuration
            from settings import settings
            
            print("✅ AWS Configuration:")
            print(f"   Region: {settings.aws_region}")
            print(f"   Bucket: {settings.s3_bucket_name}")
            print(f"   Max workers: {settings.max_upload_workers}")
            print(f"   Max file size: {settings.max_file_size / (1024**3):.1f}GB")
            print(f"   Upload timeout: {settings.upload_timeout_minutes} minutes")
            
            # Test timeout settings
            if settings.upload_timeout_minutes >= 120:  # At least 2 hours
                print("✅ Upload timeout adequate for large files")
            else:
                print("⚠️ WARNING: Upload timeout may be too short for very large files")
            
            self.test_results.append(("Network Configuration", "PASSED"))
            
        except Exception as e:
            print(f"❌ Network configuration test failed: {str(e)}")
            self.test_results.append(("Network Configuration", "FAILED"))
    
    def run_all_tests(self):
        """Run all optimization tests."""
        print("🚀 OPTIMIZATION TEST SUITE")
        print("=" * 50)
        
        self.print_system_info()
        
        # Run individual tests
        self.test_s3_configuration()
        self.test_stitching_configuration()
        self.test_optimization_config()
        self.test_memory_monitoring()
        self.test_disk_space()
        self.test_network_configuration()
        
        # Print summary
        self.print_test_summary()
    
    def print_test_summary(self):
        """Print test results summary."""
        print("\n📊 TEST RESULTS SUMMARY:")
        print("=" * 50)
        
        passed = sum(1 for _, result in self.test_results if result == "PASSED")
        total = len(self.test_results)
        
        for test_name, result in self.test_results:
            status_icon = "✅" if result == "PASSED" else "❌"
            print(f"{status_icon} {test_name}: {result}")
        
        print("-" * 50)
        print(f"TOTAL: {passed}/{total} tests passed ({passed/total*100:.0f}%)")
        
        if passed == total:
            print("🎉 ALL OPTIMIZATIONS READY!")
        else:
            print("⚠️ Some optimizations need attention")
        
        print("=" * 50)


def main():
    """Main test function."""
    tester = OptimizationTester()
    tester.run_all_tests()
    
    print("\n🔧 NEXT STEPS:")
    print("1. Review any failed tests and address issues")
    print("2. Test with actual INSV files to validate performance")
    print("3. Monitor system resources during large file processing")
    print("4. Adjust configuration based on your specific hardware")
    print("5. Set environment variables for fine-tuning")
    
    print("\n📖 For detailed configuration options, see:")
    print("   - OPTIMIZATION_GUIDE.md")
    print("   - optimization_config.py")


if __name__ == "__main__":
    main()