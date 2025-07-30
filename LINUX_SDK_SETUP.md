# Linux SDK Setup Guide for Insta360 Stitching

This guide provides step-by-step instructions for setting up the Insta360 MediaSDK on Linux for video stitching functionality.

## Prerequisites

- Ubuntu 20.04 or later (recommended)
- g++ compiler (version 9.4.0 or later)
- CUDA 11.1 (optional, for GPU acceleration)
- At least 4GB RAM
- 10GB free disk space

## Installation Options

### Option 1: Install from Debian Package (Recommended)

1. **Install the SDK package:**
   ```bash
   sudo dpkg -i linux-sdk/MediaSDK-3.0.1/libMediaSDK-dev-3.0.1.2-20250418_153137-amd64.deb
   ```

2. **Verify installation:**
   ```bash
   which stitcherSDKTest
   stitcherSDKTest --help
   ```

### Option 2: Compile from Source

1. **Navigate to the example directory:**
   ```bash
   cd linux-sdk/MediaSDK-3.0.1/example
   ```

2. **Compile the example:**
   ```bash
   g++ main.cc -std=c++11 -lMediaSDK -o testSDKDemo
   ```

3. **Make executable:**
   ```bash
   chmod +x testSDKDemo
   ```

4. **Test compilation:**
   ```bash
   ./testSDKDemo --help
   ```

## Model Files

The SDK requires AI model files for advanced stitching features. These are located in:
```
linux-sdk/MediaSDK-3.0.1/modelfile/
```

Required model files:
- `ai_stitcher_v2.ins` - AI stitching model
- `colorplus_model.ins` - Color enhancement model
- `deflicker_86ccba0d.ins` - Deflicker model
- `jpg_denoise_9d006262.ins` - Denoise model

## Configuration

### Environment Variables

Add the following to your `.bashrc` or `.profile`:

```bash
# SDK library path
export LD_LIBRARY_PATH="/usr/local/lib:$LD_LIBRARY_PATH"

# SDK binary path (if installed system-wide)
export PATH="/usr/local/bin:$PATH"
```

### SDK Configuration

The processor automatically detects and configures:
- SDK executable location
- Model file paths
- Working directory
- Environment variables

## Testing the Setup

### 1. Check SDK Status

The processor includes a status check method:

```python
from utils.insta360_processor import insta360_processor

# Check Linux SDK status
status = await insta360_processor.get_linux_sdk_status()
print(status)
```

### 2. Validate Setup

```python
# Validate Linux SDK setup
validation = await insta360_processor.validate_linux_sdk_setup()
print(validation)
```

### 3. Test with Sample Files

1. **Prepare test .insv files** (at least 2 files required)
2. **Run stitching test:**
   ```python
   result = await insta360_processor.stitch_videos(
       input_paths=["video1.insv", "video2.insv"],
       output_path="stitched_output.mp4",
       configuration={
           "stitch_type": "optflow",
           "output_width": 1920,
           "output_height": 960,
           "enable_cuda": True
       }
   )
   print(result)
   ```

## Troubleshooting

### Common Issues

1. **"SDK executable not found"**
   - Verify the SDK is installed: `which stitcherSDKTest`
   - Check if compiled executable exists: `ls -la linux-sdk/MediaSDK-3.0.1/example/testSDKDemo`

2. **"Model files not found"**
   - Verify model files exist: `ls -la linux-sdk/MediaSDK-3.0.1/modelfile/`
   - Check file permissions: `chmod 644 linux-sdk/MediaSDK-3.0.1/modelfile/*.ins`

3. **"Library not found" errors**
   - Install missing dependencies: `sudo apt-get install libcuda1-11-1`
   - Set LD_LIBRARY_PATH: `export LD_LIBRARY_PATH="/usr/local/lib:$LD_LIBRARY_PATH"`

4. **Compilation errors**
   - Check g++ version: `g++ --version`
   - Install required packages: `sudo apt-get install build-essential`
   - Verify MediaSDK library: `ldconfig -p | grep MediaSDK`

### Performance Optimization

1. **Enable CUDA acceleration:**
   ```python
   configuration = {
       "enable_cuda": True,
       "enable_stitchfusion": True
   }
   ```

2. **Use optimal stitch types:**
   - `optflow` - Fast, good quality
   - `aistitch` - Best quality, slower
   - `dynamicstitch` - Adaptive stitching

3. **Adjust output resolution:**
   ```python
   configuration = {
       "output_width": 1920,
       "output_height": 960  # 2:1 aspect ratio for 360° videos
   }
   ```

## Advanced Configuration

### Stitching Types

- **optflow** - Optical flow based stitching (default, fast)
- **aistitch** - AI-powered stitching (best quality, slower)
- **dynamicstitch** - Dynamic stitching (adaptive)
- **template** - Template-based stitching (basic)

### Quality Settings

```python
configuration = {
    "stitch_type": "aistitch",
    "enable_colorplus": True,      # Color enhancement
    "enable_denoise": True,        # Noise reduction
    "enable_deflicker": True,      # Remove flickering
    "enable_stitchfusion": True,   # Stitch fusion
    "bitrate": 10000000           # 10Mbps output bitrate
}
```

## Integration with API

The Linux SDK is automatically integrated with the stitching API endpoints:

- `POST /api/stitching/{capture_id}/start` - Start stitching
- `GET /api/stitching/{capture_id}/status` - Check status
- `GET /api/stitching/{capture_id}/videos` - Get stitched videos

## Monitoring and Logs

The processor provides comprehensive logging:

```python
import logging
logging.getLogger('utils.insta360_processor').setLevel(logging.DEBUG)
```

Progress monitoring includes:
- Real-time progress updates
- Database status tracking
- Error reporting
- Performance metrics

## Support

For issues with the Linux SDK setup:

1. Check the status: `await insta360_processor.get_linux_sdk_status()`
2. Review logs in `logs/` directory
3. Verify all prerequisites are met
4. Test with minimal configuration first

## Performance Benchmarks

Typical performance on Ubuntu 20.04 with CUDA:

- **2-minute .insv files**: ~3-5 minutes processing time
- **4K output**: ~5-8 minutes processing time
- **AI stitching**: ~2x slower than optflow
- **Memory usage**: ~2-4GB RAM

## Security Considerations

- Model files are read-only
- Temporary files are cleaned up automatically
- No network access required for processing
- All processing is local 