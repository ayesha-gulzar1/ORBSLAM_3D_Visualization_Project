#!/usr/bin/env python3
"""
Test script for Linux SDK setup and functionality.
Run this script to verify your Linux SDK installation.
"""

import asyncio
import os
import sys
from pathlib import Path

# Add the project root to Python path
project_root = Path(__file__).parent
sys.path.insert(0, str(project_root))

from utils.insta360_processor import insta360_processor
from utils.logger import logger

async def test_linux_sdk_setup():
    """Test Linux SDK setup and configuration."""
    print("🔍 Testing Linux SDK Setup...")
    print("=" * 50)
    
    # Check OS
    print(f"Operating System: {insta360_processor.current_os}")
    
    if insta360_processor.current_os != "linux":
        print("❌ This test is designed for Linux systems only.")
        return False
    
    # Test 1: Check SDK status
    print("\n📋 Test 1: SDK Status Check")
    print("-" * 30)
    status = await insta360_processor.get_linux_sdk_status()
    
    print(f"SDK Available: {'✅' if status['sdk_available'] else '❌'}")
    print(f"Model Files: {'✅' if status['model_files_available'] else '❌'}")
    print(f"Compilation Ready: {'✅' if status['compilation_ready'] else '❌'}")
    
    if status['executable_path']:
        print(f"Executable Path: {status['executable_path']}")
    
    if status['errors']:
        print("\n❌ Errors found:")
        for error in status['errors']:
            print(f"  - {error}")
    
    if status['setup_guide']:
        print("\n📖 Setup Guide:")
        for step in status['setup_guide']:
            print(f"  {step}")
    
    # Test 2: Validate setup
    print("\n🔧 Test 2: Setup Validation")
    print("-" * 30)
    validation = await insta360_processor.validate_linux_sdk_setup()
    
    print(f"SDK Executable: {'✅' if validation['sdk_executable'] else '❌'}")
    print(f"Model Files: {'✅' if validation['model_files_available'] else '❌'}")
    print(f"Compilation Ready: {'✅' if validation['compilation_ready'] else '❌'}")
    
    if validation['errors']:
        print("\n❌ Validation errors:")
        for error in validation['errors']:
            print(f"  - {error}")
    
    # Test 3: Check SDK verification
    print("\n🔍 Test 3: SDK Verification")
    print("-" * 30)
    
    # Re-run verification
    insta360_processor._verify_sdk_installation()
    
    if hasattr(insta360_processor, 'sdk_executable') and insta360_processor.sdk_executable:
        print(f"✅ SDK Executable: {insta360_processor.sdk_executable}")
        
        # Check if executable exists
        if os.path.exists(insta360_processor.sdk_executable):
            print("✅ Executable file exists")
            
            # Check if executable
            if os.access(insta360_processor.sdk_executable, os.X_OK):
                print("✅ Executable has execute permissions")
            else:
                print("❌ Executable lacks execute permissions")
        else:
            print("❌ Executable file not found")
    else:
        print("❌ No SDK executable configured")
    
    # Test 4: Check model files
    print("\n📁 Test 4: Model Files Check")
    print("-" * 30)
    
    model_path = os.path.join(project_root, "linux-sdk", "MediaSDK-3.0.1", "modelfile")
    if os.path.exists(model_path):
        print(f"✅ Model directory exists: {model_path}")
        
        required_models = [
            "ai_stitcher_v2.ins",
            "colorplus_model.ins", 
            "deflicker_86ccba0d.ins",
            "jpg_denoise_9d006262.ins"
        ]
        
        for model in required_models:
            model_file = os.path.join(model_path, model)
            if os.path.exists(model_file):
                size = os.path.getsize(model_file)
                print(f"✅ {model} ({size / (1024*1024):.1f}MB)")
            else:
                print(f"❌ {model} (missing)")
    else:
        print(f"❌ Model directory not found: {model_path}")
    
    # Test 5: Test compilation if needed
    print("\n🔨 Test 5: Compilation Test")
    print("-" * 30)
    
    if not status['sdk_available'] and status['compilation_ready']:
        print("Attempting to compile Linux SDK example...")
        success = await insta360_processor.compile_linux_sdk_example()
        
        if success:
            print("✅ Compilation successful")
            # Re-check status
            new_status = await insta360_processor.get_linux_sdk_status()
            if new_status['sdk_available']:
                print("✅ SDK now available after compilation")
            else:
                print("❌ SDK still not available after compilation")
        else:
            print("❌ Compilation failed")
    else:
        print("Skipping compilation test (SDK already available or not ready)")
    
    # Summary
    print("\n📊 Summary")
    print("=" * 50)
    
    all_good = (
        status['sdk_available'] and 
        status['model_files_available'] and 
        len(status['errors']) == 0
    )
    
    if all_good:
        print("🎉 Linux SDK setup is complete and ready for use!")
        print("\nYou can now use the stitching functionality:")
        print("1. Upload .insv files to a capture")
        print("2. Start stitching via API: POST /api/stitching/{capture_id}/start")
        print("3. Monitor progress: GET /api/stitching/{capture_id}/status")
        return True
    else:
        print("⚠️  Linux SDK setup needs attention.")
        print("\nPlease follow the setup guide above to resolve issues.")
        return False

async def test_stitching_configuration():
    """Test stitching configuration generation."""
    print("\n⚙️  Test 6: Stitching Configuration")
    print("-" * 30)
    
    if insta360_processor.current_os != "linux":
        print("Skipping (not Linux)")
        return
    
    # Test configuration generation
    base_config = {
        "stitch_type": "aistitch",
        "output_width": 1920,
        "output_height": 960
    }
    
    linux_config = insta360_processor._get_linux_sdk_configuration(base_config)
    
    print("Linux SDK Configuration:")
    for key, value in linux_config.items():
        print(f"  {key}: {value}")
    
    # Test command building
    input_paths = ["/tmp/test1.insv", "/tmp/test2.insv"]
    output_path = "/tmp/output.mp4"
    
    cmd_args = insta360_processor._build_stitch_command(input_paths, output_path, linux_config)
    
    print(f"\nGenerated Command:")
    print(" ".join(cmd_args))

def main():
    """Main test function."""
    print("🚀 Linux SDK Setup Test")
    print("=" * 50)
    
    # Run tests
    success = asyncio.run(test_linux_sdk_setup())
    asyncio.run(test_stitching_configuration())
    
    if success:
        print("\n✅ All tests passed! Linux SDK is ready.")
        sys.exit(0)
    else:
        print("\n❌ Some tests failed. Please check the setup guide.")
        sys.exit(1)

if __name__ == "__main__":
    main() 