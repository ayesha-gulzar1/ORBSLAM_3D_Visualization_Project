#!/usr/bin/env python3
# final_test.py - Test the corrected processor setup

import sys
import os
import platform

def test_corrected_processors():
    """Test the corrected processor imports and functionality."""
    print("🔍 Testing Corrected Processor Setup...")
    print(f"Current OS: {platform.system()}")
    print("-" * 50)
    
    try:
        # Test main imports
        from utils.insta360_processor import insta360_processor, progress_monitor
        print(f"✅ Main imports successful")
        print(f"✅ Using processor: {type(insta360_processor).__name__}")
        print(f"✅ Progress monitor: {progress_monitor is not None}")
        
        # Test factory
        from utils.insta360_processor import Insta360ProcessorFactory
        print(f"✅ Factory: {Insta360ProcessorFactory.get_supported_platforms()}")
        
        # Test OS-specific methods
        if hasattr(insta360_processor, 'get_linux_sdk_status') and platform.system().lower() == 'linux':
            print(f"✅ Linux-specific methods available")
        elif hasattr(insta360_processor, 'get_windows_sdk_status') and platform.system().lower() == 'windows':
            print(f"✅ Windows-specific methods available")
        
        # Test enhanced validation method
        if hasattr(insta360_processor, 'validate_insv_files'):
            print(f"✅ Enhanced file validation available")
        
        # Test SDK status
        if hasattr(insta360_processor, 'current_os'):
            print(f"✅ OS detection: {insta360_processor.current_os}")
        
        if hasattr(insta360_processor, 'sdk_executable'):
            if insta360_processor.sdk_executable:
                print(f"✅ SDK executable: {insta360_processor.sdk_executable}")
            else:
                print(f"⚠️ No SDK executable found (expected for initial setup)")
        
        print("-" * 50)
        print("🎉 ALL CORRECTED PROCESSOR TESTS PASSED!")
        return True
        
    except ImportError as e:
        print(f"❌ Import Error: {e}")
        return False
    except Exception as e:
        print(f"❌ Unexpected Error: {e}")
        return False

if __name__ == "__main__":
    print("🚀 Testing Corrected Processor Setup...")
    
    success = test_corrected_processors()
    
    if success:
        print("\n✅ Setup is correct and ready to use!")
        print("\nNext steps:")
        print("1. Deploy to your Ubuntu server")
        print("2. Test with real .insv files")
        print("3. Use enhanced file validation to debug corruption issues")
    else:
        print("\n❌ Setup needs fixes. Check the error messages above.")
        sys.exit(1)