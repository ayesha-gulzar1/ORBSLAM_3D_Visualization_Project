
from fastapi import APIRouter, HTTPException, Depends
from utils.insta360_processor import insta360_processor
from utils.auth_helpers import get_current_user
import platform

diagnostic_router = APIRouter(prefix="/diagnostic", tags=["diagnostic"])

@diagnostic_router.get("/linux-sdk-status")
async def get_linux_sdk_status(current_user: dict = Depends(get_current_user)):
    """Get comprehensive Linux SDK status and diagnostics."""
    if platform.system().lower() != "linux":
        return {"error": "Not running on Linux", "current_os": platform.system()}
    
    if hasattr(insta360_processor, 'get_linux_sdk_status'):
        status = await insta360_processor.get_linux_sdk_status()
        return status
    else:
        return {"error": "Linux SDK status method not available"}

@diagnostic_router.get("/processor-info")
async def get_processor_info(current_user: dict = Depends(get_current_user)):
    """Get current processor information."""
    return {
        "processor_type": type(insta360_processor).__name__,
        "current_os": platform.system(),
        "sdk_executable": getattr(insta360_processor, 'sdk_executable', None),
        "sdk_available": hasattr(insta360_processor, 'sdk_executable') and insta360_processor.sdk_executable is not None,
        "methods_available": [method for method in dir(insta360_processor) if not method.startswith('_')]
    }

@diagnostic_router.post("/validate-insv-file")
async def validate_insv_file(
    file_path: str,
    current_user: dict = Depends(get_current_user)
):
    """Validate a specific .insv file on the server."""
    try:
        if hasattr(insta360_processor, 'validate_insv_files'):
            result = await insta360_processor.validate_insv_files([file_path])
            return {
                "file_path": file_path,
                "validation_result": result,
                "processor_type": type(insta360_processor).__name__
            }
        else:
            return {"error": "File validation not available"}
    except Exception as e:
        return {"error": str(e), "file_path": file_path}

@diagnostic_router.get("/temp-files")
async def list_temp_files(current_user: dict = Depends(get_current_user)):
    """List recent temporary files for debugging."""
    import os
    temp_base = "/tmp/insta360_processing"
    
    if not os.path.exists(temp_base):
        return {"temp_directory": temp_base, "exists": False}
    
    try:
        directories = []
        for item in os.listdir(temp_base):
            item_path = os.path.join(temp_base, item)
            if os.path.isdir(item_path):
                files_info = []
                for file in os.listdir(item_path):
                    if file.endswith('.insv'):
                        file_path = os.path.join(item_path, file)
                        file_size = os.path.getsize(file_path)
                        
                        # Read first 32 bytes for header check
                        with open(file_path, 'rb') as f:
                            header = f.read(32)
                            header_hex = header.hex()
                        
                        files_info.append({
                            "name": file,
                            "size_mb": round(file_size / (1024*1024), 2),
                            "header_hex": header_hex
                        })
                
                if files_info:  # Only include directories with .insv files
                    directories.append({
                        "directory": item,
                        "insv_files": files_info
                    })
        
        return {
            "temp_directory": temp_base,
            "exists": True,
            "recent_directories": directories[-5:]  # Last 5 directories
        }
    except Exception as e:
        return {"error": str(e), "temp_directory": temp_base}

# Don't forget to include the router in your main app
# from api.diagnostic import diagnostic_router
# app.include_router(diagnostic_router)