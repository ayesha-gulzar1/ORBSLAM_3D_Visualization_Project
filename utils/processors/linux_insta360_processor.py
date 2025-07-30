# utils/processors/linux_insta360_processor.py
import os
import subprocess
import asyncio
from typing import List, Dict, Tuple
import platform
import sys
import hashlib

# Add project root to path
sys.path.append(os.path.dirname(os.path.dirname(os.path.dirname(__file__))))

from utils.processors.base_insta360_processor import BaseInsta360Processor
from settings import settings
from utils.logger import logger

class LinuxInsta360Processor(BaseInsta360Processor):
    """
    Linux-specific implementation of Insta360 video processing and stitching.
    Handles Linux SDK integration, compilation, and Linux-specific path handling.
    Enhanced with better error handling and file validation.
    """
    
    def _initialize_os_specific(self):
        """Initialize Linux-specific properties."""
        self.sdk_bin_path = settings.get_sdk_bin_path()
        logger.info(f"Initializing Linux Insta360 Processor")
        logger.info(f"SDK bin path: {self.sdk_bin_path}")
    
    def _verify_sdk_installation(self):
        """Verify Linux SDK installation with enhanced detection."""
        try:
            # Check if the SDK binary directory exists
            if not os.path.exists(self.sdk_bin_path):
                logger.warning(f"Linux Insta360 SDK not found at: {self.sdk_bin_path}")
                logger.warning("For Linux SDK, you need to:")
                logger.warning("1. Install the SDK package: sudo dpkg -i libMediaSDK-dev-3.0.1.2-20250418_153137-amd64.deb")
                logger.warning("2. Or compile from source: g++ main.cc -std=c++11 -lMediaSDK -o testSDKDemo")
                logger.warning("3. Make sure the compiled executable is in the SDK bin directory")
                self.sdk_executable = None
                return
            
            # Enhanced executable detection for Linux
            possible_executables = [
                "stitcherSDKTest",            # Main Linux SDK executable (after installation)
                "testSDKDemo",                # Compiled from main.cc example
                "MediaSDKTest",               # Linux executable
                "main",                       # Standard Linux name
                "MediaSDK",                   # Alternative Linux name
                "insta360_sdk",               # Generic name
                "stitcher",                   # Linux stitcher executable
                "realtime_stitcher_demo",     # From Linux SDK example
                "CameraSDKTest"               # From CameraSDK-2.0.2
            ]
            
            # Also check for compiled executables in project directory
            project_linux_sdk_path = os.path.join(os.getcwd(), "linux-sdk")
            if os.path.exists(project_linux_sdk_path):
                # Check CameraSDK bin directory
                camera_sdk_bin = os.path.join(project_linux_sdk_path, "CameraSDK-2.0.2", "bin")
                if os.path.exists(camera_sdk_bin):
                    possible_executables.insert(0, os.path.join(camera_sdk_bin, "CameraSDKTest"))
                
                # Check if we need to compile the example
                example_dir = os.path.join(project_linux_sdk_path, "MediaSDK-3.0.1", "example")
                if os.path.exists(example_dir):
                    compiled_exe = os.path.join(example_dir, "testSDKDemo")
                    if os.path.exists(compiled_exe):
                        possible_executables.insert(0, compiled_exe)
                    else:
                        logger.info("Linux SDK example found but not compiled. You can compile it with:")
                        logger.info(f"cd {example_dir} && g++ main.cc -std=c++11 -lMediaSDK -o testSDKDemo")
            
            sdk_executable = None
            for exe_name in possible_executables:
                exe_path = os.path.join(self.sdk_bin_path, exe_name)
                if os.path.exists(exe_path) and os.path.isfile(exe_path):
                    sdk_executable = exe_path
                    logger.info(f"Found Linux SDK executable: {sdk_executable}")
                    break
            
            if not sdk_executable:
                # List available files for debugging
                try:
                    files_in_bin = os.listdir(self.sdk_bin_path)
                    logger.warning(f"No recognized Linux executable found. Available files: {files_in_bin}")
                    logger.warning("For Linux, you may need to:")
                    logger.warning("1. Install the SDK: sudo dpkg -i libMediaSDK-dev-3.0.1.2-20250418_153137-amd64.deb")
                    logger.warning("2. Or compile the example: cd linux-sdk/MediaSDK-3.0.1/example && g++ main.cc -std=c++11 -lMediaSDK -o testSDKDemo")
                    logger.warning("3. Copy the compiled executable to the bin directory")
                except:
                    logger.warning(f"Cannot list directory: {self.sdk_bin_path}")
                
                self.sdk_executable = None
                return
            
            # Store the found executable
            self.sdk_executable = sdk_executable
            
            # Enhanced model file detection for Linux
            # Check for model files in project Linux SDK directory first
            project_model_path = os.path.join(os.getcwd(), "linux-sdk", "MediaSDK-3.0.1", "modelfile")
            if os.path.exists(project_model_path):
                sdk_model_path = project_model_path
                logger.info(f"Using Linux SDK model files from: {sdk_model_path}")
            else:
                # Fallback to SDK installation directory
                sdk_model_path = os.path.join(self.sdk_bin_path, "..", "modelfile")
            
            # Check for required model files
            model_files = [
                "ai_stitch_model.ins",
                "ai_stitcher_model_v2.ins", 
                "ai_stitch_6d6b9d97.ins",      # Additional Linux model
                "colorplus_model.ins",
                "deflicker_86ccba0d.ins",
                "defringe_hr_dynamic_7b56e80f.ins",
                "defringe_lr_dynamic_e28c1212.ins",  # Additional Linux model
                "jpg_denoise_9d006262.ins"
            ]
            
            missing_models = []
            for model_file in model_files:
                model_path = os.path.join(sdk_model_path, model_file)
                if not os.path.exists(model_path):
                    missing_models.append(model_file)
            
            if missing_models:
                logger.warning(f"Missing Linux model files: {missing_models}. Some features may not work.")
            else:
                logger.info(f"✅ All Linux model files found in: {sdk_model_path}")
            
            logger.info(f"Linux Insta360 SDK verification completed. Executable: {self.sdk_executable}")
            
        except Exception as e:
            logger.warning(f"Linux SDK verification failed: {str(e)}")
            self.sdk_executable = None
    
    def _get_sdk_configuration(self, base_config: Dict) -> Dict:
        """Get Linux SDK specific configuration with very conservative defaults."""
        config = base_config.copy() if base_config else {}
        
        # IMPROVED: Very conservative Linux SDK defaults
        linux_defaults = {
            'stitch_type': 'optflow',           # Most stable
            'output_width': 1920,
            'output_height': 960,
            'enable_cuda': False,               # Disable CUDA initially to avoid GPU issues
            'enable_stitchfusion': True,        # This seems to work
            'enable_flowstate': False,          # Disable advanced features initially
            'enable_colorplus': False,          # Disable enhancement features
            'enable_denoise': False,            # Disable enhancement features  
            'enable_deflicker': False,          # Disable enhancement features
            'camera_accessory_type': 0
        }
        
        # Merge with provided config
        for key, default_value in linux_defaults.items():
            if key not in config:
                config[key] = default_value
        
        return config
    
    def _build_stitch_command(self, input_paths: List[str], output_path: str, configuration: Dict) -> List[str]:
        """Build Linux-specific stitch command with corrected syntax based on actual SDK behavior."""
        config = configuration or {}
        output_width = config.get('output_width', 1920)
        output_height = config.get('output_height', 960)
        
        # FIXED: Use single dash (-) not double dash (--) based on your error logs
        cmd_args = [
            self.sdk_executable,
            "-inputs"  # Single dash, not double dash
        ]
        
        # Add input files with absolute paths
        for path in input_paths:
            abs_path = os.path.abspath(path)
            cmd_args.append(abs_path)
        
        cmd_args.extend([
            "-output", os.path.abspath(output_path),
            "-stitch_type", config.get('stitch_type', 'optflow'),
            "-output_size", f"{output_width}x{output_height}",
            "-camera_accessory_type", str(config.get('camera_accessory_type', 0))
        ])
        
        # IMPROVED: More conservative Linux-specific options
        if config.get('enable_stitchfusion', True):
            cmd_args.append("-enable_stitchfusion")  # Single dash
        
        if config.get('enable_flowstate', False):
            cmd_args.append("-enable_flowstate")
        
        # Add model paths only if they exist and stitch type requires them
        model_base = os.path.join(os.getcwd(), "linux-sdk", "MediaSDK-3.0.1", "modelfile")
        
        if config.get('stitch_type') == 'aistitch':
            # Try multiple AI model names
            ai_model_names = ["ai_stitcher_v2.ins", "ai_stitcher_model_v2.ins", "ai_stitch_model.ins"]
            for model_name in ai_model_names:
                ai_model = os.path.join(model_base, model_name)
                if os.path.exists(ai_model):
                    cmd_args.extend(["-ai_stitching_model", ai_model])
                    logger.info(f"Using AI model: {ai_model}")
                    break
            else:
                logger.warning(f"No AI model found in {model_base}")
        
        # Add enhancement models only if explicitly enabled
        if config.get('enable_colorplus', False):
            colorplus_model = os.path.join(model_base, "colorplus_model.ins")
            if os.path.exists(colorplus_model):
                cmd_args.extend(["-enable_colorplus", "-colorplus_model", colorplus_model])
        
        if config.get('enable_deflicker', False):
            deflicker_model = os.path.join(model_base, "deflicker_86ccba0d.ins")
            if os.path.exists(deflicker_model):
                cmd_args.extend(["-enable_deflicker", "-deflicker_model", deflicker_model])
        
        if config.get('enable_denoise', False):
            denoise_model = os.path.join(model_base, "jpg_denoise_9d006262.ins")
            if os.path.exists(denoise_model):
                cmd_args.extend(["-enable_denoise", "-image_denoise_model", denoise_model])
        
        # Add bitrate if specified
        if config.get('bitrate'):
            cmd_args.extend(["-bitrate", str(config['bitrate'])])
        
        return cmd_args
    
    async def _try_compile_sdk(self) -> bool:
        """Try to compile the Linux SDK example if not already compiled."""
        try:
            example_dir = os.path.join(os.getcwd(), "linux-sdk", "MediaSDK-3.0.1", "example")
            compiled_exe = os.path.join(example_dir, "testSDKDemo")
            
            # Check if already compiled
            if os.path.exists(compiled_exe):
                logger.info("Linux SDK example already compiled")
                return True
            
            # Check if source files exist
            main_cc = os.path.join(example_dir, "main.cc")
            if not os.path.exists(main_cc):
                logger.warning("Linux SDK main.cc not found")
                return False
            
            logger.info("Compiling Linux SDK example...")
            
            # Run compilation command
            cmd = ["g++", "main.cc", "-std=c++11", "-lMediaSDK", "-o", "testSDKDemo"]
            
            process = await asyncio.get_event_loop().run_in_executor(
                self.executor,
                lambda: subprocess.run(cmd, cwd=example_dir, capture_output=True, text=True)
            )
            
            if process.returncode == 0:
                logger.info("✅ Linux SDK example compiled successfully")
                return True
            else:
                logger.error(f"❌ Linux SDK compilation failed: {process.stderr}")
                return False
                
        except Exception as e:
            logger.error(f"Error compiling Linux SDK example: {str(e)}")
            return False
    
    def _process_paths(self, input_paths: List[str], output_path: str) -> Tuple[List[str], str]:
        """Process and validate Linux file paths with enhanced checks."""
        processed_input_paths = []
        
        for path in input_paths:
            abs_path = os.path.abspath(path)
            
            if not os.path.exists(abs_path):
                logger.error(f"❌ Input file not found: {abs_path}")
                raise FileNotFoundError(f"Input file not found: {abs_path}")
            
            # Additional file permissions check
            if not os.access(abs_path, os.R_OK):
                logger.error(f"❌ No read permission for: {abs_path}")
                raise PermissionError(f"No read permission for: {abs_path}")
            
            file_size = os.path.getsize(abs_path)
            logger.info(f"✅ Validated input: {abs_path} ({file_size / (1024*1024):.2f}MB)")
            processed_input_paths.append(abs_path)
        
        processed_output_path = os.path.abspath(output_path)
        
        return processed_input_paths, processed_output_path
    
    def _setup_environment(self) -> Tuple[str, Dict]:
        """Enhanced Linux environment setup for SDK execution."""
        # For Linux, set working directory to the SDK example directory for model file access
        if "linux-sdk" in self.sdk_executable:
            working_directory = os.path.join(os.getcwd(), "linux-sdk", "MediaSDK-3.0.1", "example")
        else:
            working_directory = os.path.dirname(self.sdk_executable)
        
        env = os.environ.copy()
        
        # Enhanced library path setup
        sdk_lib_paths = [
            os.path.join(os.getcwd(), "linux-sdk", "MediaSDK-3.0.1", "lib"),
            os.path.join(os.getcwd(), "linux-sdk", "MediaSDK-3.0.1"),
            "/usr/local/lib",
            "/usr/lib"
        ]
        
        existing_ld_path = env.get('LD_LIBRARY_PATH', '')
        new_ld_path = ':'.join([path for path in sdk_lib_paths if os.path.exists(path)])
        if existing_ld_path:
            new_ld_path = f"{new_ld_path}:{existing_ld_path}"
        
        env['LD_LIBRARY_PATH'] = new_ld_path
        env['PATH'] = f"{working_directory}:{env.get('PATH', '')}"
        
        logger.info(f"🔧 Linux environment setup:")
        logger.info(f"   Working dir: {working_directory}")
        logger.info(f"   LD_LIBRARY_PATH: {new_ld_path[:100]}...")
        
        return working_directory, env
    
    def _get_stitch_types_to_try(self) -> List[str]:
        """
        Get Linux-specific stitch types in optimal order.
        Based on your error logs, start with most compatible types first.
        """
        # IMPROVED: Start with most compatible types first
        return [
            "optflow",        # Most stable for Linux SDK
            "template",       # Basic template matching
            "dynamicstitch"   # More advanced but can be unstable
            # Remove "aistitch" completely initially - it's causing issues
        ]
    
    # IMPROVED: Enhanced Linux-specific file validation
    async def validate_insv_files_linux(self, file_paths: List[str]) -> Dict:
        """Enhanced Linux-specific validation for .insv files."""
        validation_results = []
        
        for path in file_paths:
            try:
                logger.info(f"🔍 LINUX VALIDATION: {path}")
                
                # Check file exists and size
                if not os.path.exists(path):
                    validation_results.append(f"File not found: {path}")
                    continue
                    
                size = os.path.getsize(path)
                logger.info(f"📁 File size: {size / (1024*1024):.2f}MB")
                
                if size < 10 * 1024 * 1024:  # Less than 10MB is suspicious for .insv
                    validation_results.append(f"File too small for .insv format: {path}")
                    continue
                
                # Enhanced header validation - be VERY specific about .insv format
                with open(path, 'rb') as f:
                    # Read first 1024 bytes for thorough header check
                    header = f.read(1024)
                    
                    # Log the actual header for debugging
                    hex_dump = ' '.join(f'{b:02x}' for b in header[:32])
                    logger.info(f"🔍 File header (first 32 bytes): {hex_dump}")
                    
                    # Check for Insta360 specific signatures
                    valid_insv_signatures = [
                        b'INSP',                    # Standard Insta360 signature
                        b'8BPS',                    # Alternative signature
                        b'ftypINSV',               # INSV container format
                        b'ftypINSP',               # INSP container format
                        b'\x00\x00\x00\x20ftyp',  # MP4-like container start
                    ]
                    
                    is_valid_insv = False
                    found_signature = None
                    
                    for sig in valid_insv_signatures:
                        if sig in header[:256]:  # Check first 256 bytes
                            is_valid_insv = True
                            found_signature = sig
                            break
                    
                    if not is_valid_insv:
                        logger.error(f"🚨 INVALID .insv HEADER: {path}")
                        logger.error(f"   Expected signatures: {[sig.hex() for sig in valid_insv_signatures]}")
                        logger.error(f"   Found header: {hex_dump}")
                        validation_results.append(f"Invalid .insv header format: {path}")
                        continue
                    
                    logger.info(f"✅ Valid .insv signature found: {found_signature} in {path}")
                
                # Additional Linux-specific checks
                # Check if file is readable by current user
                if not os.access(path, os.R_OK):
                    validation_results.append(f"File not readable: {path}")
                    continue
                
                # Check if file is not corrupted by trying to read a chunk from middle
                try:
                    with open(path, 'rb') as f:
                        f.seek(size // 2)  # Go to middle of file
                        middle_chunk = f.read(1024)
                        if len(middle_chunk) < 1024 and size > 1024 * 1024:  # Should be able to read from middle
                            validation_results.append(f"File appears corrupted (cannot read from middle): {path}")
                            continue
                except Exception as e:
                    validation_results.append(f"File read error: {path} - {str(e)}")
                    continue
                    
                logger.info(f"✅ Linux validation passed for: {path}")
                        
            except Exception as e:
                validation_results.append(f"Validation error for {path}: {str(e)}")
                logger.error(f"❌ Validation error for {path}: {str(e)}")
        
        return {
            "valid": len(validation_results) == 0,
            "errors": validation_results
        }
    
    # IMPROVED: Override the base validation with Linux-specific version
    async def validate_insv_files(self, file_paths: List[str]) -> Dict:
        """Use Linux-specific validation."""
        return await self.validate_insv_files_linux(file_paths)
    
    async def get_linux_sdk_status(self) -> Dict:
        """Get comprehensive Linux SDK status and setup information."""
        status = {
            "os": self.current_os,
            "sdk_available": False,
            "executable_path": None,
            "model_files_available": False,
            "compilation_ready": False,
            "setup_guide": [],
            "errors": []
        }
        
        try:
            # Check if we're on Linux
            if self.current_os != "linux":
                status["errors"].append("Not running on Linux")
                return status
            
            # Check SDK executable
            if hasattr(self, 'sdk_executable') and self.sdk_executable:
                if os.path.exists(self.sdk_executable):
                    status["sdk_available"] = True
                    status["executable_path"] = self.sdk_executable
                    
                    # Get file info
                    stat_info = os.stat(self.sdk_executable)
                    status["executable_permissions"] = oct(stat_info.st_mode)[-3:]
                    status["executable_size_mb"] = stat_info.st_size / (1024*1024)
                    status["is_executable"] = os.access(self.sdk_executable, os.X_OK)
                else:
                    status["errors"].append(f"SDK executable not found: {self.sdk_executable}")
            else:
                status["errors"].append("No SDK executable configured")
            
            # Check model files
            model_path = os.path.join(os.getcwd(), "linux-sdk", "MediaSDK-3.0.1", "modelfile")
            if os.path.exists(model_path):
                required_models = ["ai_stitcher_v2.ins", "colorplus_model.ins", "deflicker_86ccba0d.ins"]
                available_models = []
                for model in required_models:
                    if os.path.exists(os.path.join(model_path, model)):
                        available_models.append(model)
                
                status["available_models"] = available_models
                if len(available_models) >= 2:  # At least 2 models available
                    status["model_files_available"] = True
                else:
                    status["errors"].append(f"Missing model files. Available: {available_models}")
            else:
                status["errors"].append("Model files directory not found")
            
            # Check compilation readiness
            example_dir = os.path.join(os.getcwd(), "linux-sdk", "MediaSDK-3.0.1", "example")
            if os.path.exists(os.path.join(example_dir, "main.cc")):
                status["compilation_ready"] = True
            else:
                status["errors"].append("SDK source files not found")
            
            # Check library dependencies if executable exists
            if status["sdk_available"]:
                try:
                    result = subprocess.run(['ldd', self.sdk_executable], capture_output=True, text=True, timeout=10)
                    if result.returncode == 0:
                        missing_libs = [line.strip() for line in result.stdout.split('\n') if 'not found' in line]
                        status["missing_libraries"] = missing_libs
                        status["has_missing_libs"] = len(missing_libs) > 0
                    else:
                        status["ldd_error"] = result.stderr
                except Exception as e:
                    status["ldd_exception"] = str(e)
            
            # Generate setup guide
            if not status["sdk_available"]:
                status["setup_guide"].extend([
                    "1. Install Linux SDK: sudo dpkg -i linux-sdk/MediaSDK-3.0.1/libMediaSDK-dev-3.0.1.2-20250418_153137-amd64.deb",
                    "2. Or compile from source: cd linux-sdk/MediaSDK-3.0.1/example && g++ main.cc -std=c++11 -lMediaSDK -o testSDKDemo",
                    "3. Make sure the compiled executable is executable: chmod +x testSDKDemo"
                ])
            
            if not status["model_files_available"]:
                status["setup_guide"].append("4. Verify model files are in linux-sdk/MediaSDK-3.0.1/modelfile/")
            
            if status.get("has_missing_libs", False):
                status["setup_guide"].append("5. Install missing system libraries: sudo apt-get install build-essential libstdc++6 libc6-dev")
            
        except Exception as e:
            status["errors"].append(f"Status check error: {str(e)}")
        
        return status
    
    async def diagnose_linux_sdk_setup(self) -> Dict:
        """Comprehensive Linux SDK diagnosis tool."""
        diagnosis = {
            "system_info": {},
            "sdk_status": {},
            "file_permissions": {},
            "library_dependencies": {},
            "recommendations": []
        }
        
        try:
            # System information
            diagnosis["system_info"] = {
                "os": platform.system(),
                "architecture": platform.machine(),
                "python_version": platform.python_version(),
                "current_user": os.getenv('USER', 'unknown'),
                "working_directory": os.getcwd()
            }
            
            # SDK executable status
            if hasattr(self, 'sdk_executable') and self.sdk_executable:
                diagnosis["sdk_status"]["executable_path"] = self.sdk_executable
                diagnosis["sdk_status"]["executable_exists"] = os.path.exists(self.sdk_executable)
                
                if os.path.exists(self.sdk_executable):
                    stat_info = os.stat(self.sdk_executable)
                    diagnosis["sdk_status"]["executable_permissions"] = oct(stat_info.st_mode)[-3:]
                    diagnosis["sdk_status"]["executable_size"] = stat_info.st_size
                    diagnosis["sdk_status"]["is_executable"] = os.access(self.sdk_executable, os.X_OK)
            
            # Library dependencies check
            if hasattr(self, 'sdk_executable') and self.sdk_executable:
                try:
                    result = subprocess.run(['ldd', self.sdk_executable], capture_output=True, text=True)
                    if result.returncode == 0:
                        diagnosis["library_dependencies"]["ldd_output"] = result.stdout
                        missing_libs = [line for line in result.stdout.split('\n') if 'not found' in line]
                        diagnosis["library_dependencies"]["missing_libraries"] = missing_libs
                    else:
                        diagnosis["library_dependencies"]["ldd_error"] = result.stderr
                except FileNotFoundError:
                    diagnosis["library_dependencies"]["ldd_available"] = False
            
            # Generate recommendations
            if not diagnosis["sdk_status"].get("executable_exists", False):
                diagnosis["recommendations"].append("Install or compile the Linux SDK executable")
            
            if not diagnosis["sdk_status"].get("is_executable", True):
                diagnosis["recommendations"].append(f"Make SDK executable: chmod +x {self.sdk_executable}")
            
            if diagnosis["library_dependencies"].get("missing_libraries"):
                diagnosis["recommendations"].append("Install missing system libraries")
            
        except Exception as e:
            diagnosis["error"] = str(e)
        
        return diagnosis