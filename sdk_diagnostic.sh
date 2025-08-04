#!/bin/bash

# SDK Diagnostic Script for Insta360 MediaSDK
# Run this to diagnose SDK issues

SDK_PATH="/home/esha/Desktop/aibimz/AIBIMZ-EvrenAI/linux-sdk/MediaSDK"
SDK_BIN="$SDK_PATH/bin/MediaSDKTest"

echo "🔍 INSTA360 SDK DIAGNOSTIC SCRIPT"
echo "=================================="

# 1. Check if SDK directory exists
echo "1. Checking SDK directory..."
if [ -d "$SDK_PATH" ]; then
    echo "✅ SDK directory exists: $SDK_PATH"
else
    echo "❌ SDK directory not found: $SDK_PATH"
    exit 1
fi

# 2. Check if executable exists
echo "2. Checking SDK executable..."
if [ -f "$SDK_BIN" ]; then
    echo "✅ SDK executable exists: $SDK_BIN"
else
    echo "❌ SDK executable not found: $SDK_BIN"
    # List contents of bin directory
    echo "📁 Contents of bin directory:"
    ls -la "$SDK_PATH/bin/" 2>/dev/null || echo "❌ bin directory not accessible"
    exit 1
fi

# 3. Check file permissions
echo "3. Checking file permissions..."
ls -la "$SDK_BIN"
if [ -x "$SDK_BIN" ]; then
    echo "✅ Executable permissions are set"
else
    echo "❌ Missing executable permissions"
    echo "🔧 Fixing permissions..."
    chmod +x "$SDK_BIN"
    if [ -x "$SDK_BIN" ]; then
        echo "✅ Permissions fixed"
    else
        echo "❌ Failed to fix permissions"
    fi
fi

# 4. Check file type and architecture
echo "4. Checking file type..."
file "$SDK_BIN"

# 5. Check library dependencies
echo "5. Checking library dependencies..."
if command -v ldd >/dev/null 2>&1; then
    echo "📚 Library dependencies:"
    ldd "$SDK_BIN" 2>&1 | head -20
    
    # Check for missing libraries
    MISSING_LIBS=$(ldd "$SDK_BIN" 2>&1 | grep "not found")
    if [ -n "$MISSING_LIBS" ]; then
        echo "❌ Missing libraries found:"
        echo "$MISSING_LIBS"
    else
        echo "✅ All required libraries are available"
    fi
else
    echo "⚠️ ldd command not available"
fi

# 6. Check if MediaSDK library directory exists
echo "6. Checking MediaSDK library directory..."
if [ -d "$SDK_PATH" ]; then
    echo "📁 MediaSDK directory contents:"
    ls -la "$SDK_PATH/"
    
    # Look for .so files
    SO_FILES=$(find "$SDK_PATH" -name "*.so*" 2>/dev/null)
    if [ -n "$SO_FILES" ]; then
        echo "📚 Found library files:"
        echo "$SO_FILES"
    else
        echo "⚠️ No .so library files found"
    fi
else
    echo "❌ MediaSDK library directory not found"
fi

# 7. Try running the SDK with different commands
echo "7. Testing SDK executable..."

# Test 1: Version/Help
echo "🧪 Test 1: Trying --help..."
timeout 10s "$SDK_BIN" --help 2>&1 || echo "❌ --help failed or timed out"

echo "🧪 Test 2: Trying --version..."
timeout 10s "$SDK_BIN" --version 2>&1 || echo "❌ --version failed or timed out"

echo "🧪 Test 3: Trying -h..."
timeout 10s "$SDK_BIN" -h 2>&1 || echo "❌ -h failed or timed out"

echo "🧪 Test 4: Running without arguments..."
timeout 5s "$SDK_BIN" 2>&1 || echo "❌ No args failed or timed out"

# 8. Check system requirements
echo "8. Checking system requirements..."
echo "🖥️ System info:"
uname -a
echo "💾 Memory:"
free -h
echo "🔧 CPU:"
lscpu | grep "Model name" || echo "CPU info not available"

# 9. Check display/graphics
echo "9. Checking graphics capabilities..."
if command -v glxinfo >/dev/null 2>&1; then
    echo "🎮 OpenGL info:"
    glxinfo | grep -E "(OpenGL|direct rendering)" | head -5
else
    echo "⚠️ glxinfo not available (install mesa-utils)"
fi

# Check if running in headless mode
if [ -z "$DISPLAY" ]; then
    echo "🖥️ No DISPLAY set (headless mode)"
else
    echo "🖥️ DISPLAY set to: $DISPLAY"
fi

# 10. Test with library path
echo "10. Testing with LD_LIBRARY_PATH..."
export LD_LIBRARY_PATH="$SDK_PATH:$LD_LIBRARY_PATH"
echo "📚 LD_LIBRARY_PATH: $LD_LIBRARY_PATH"

echo "🧪 Test with library path:"
timeout 5s "$SDK_BIN" 2>&1 | head -10 || echo "❌ Still failed with library path"

echo ""
echo "=================================="
echo "🏁 DIAGNOSTIC COMPLETE"
echo "=================================="

# Summary recommendations
echo "📋 RECOMMENDATIONS:"
echo "1. If missing libraries found: sudo apt install them"
echo "2. If permissions issue: chmod +x $SDK_BIN"
echo "3. If architecture mismatch: check if SDK is for your system"
echo "4. If graphics issue: install mesa-utils and check OpenGL support"
echo "5. Try running in different environments (GUI vs headless)"