import boto3
from botocore.exceptions import ClientError
from settings import settings
from typing import Optional, BinaryIO, List, Dict
import asyncio
from concurrent.futures import ThreadPoolExecutor
import os
import re
import time
from fastapi import UploadFile
import mimetypes
import math
import logging

logger = logging.getLogger(__name__)

class S3Manager:
    def __init__(self):
        self.s3_client = boto3.client(
            's3',
            aws_access_key_id=settings.aws_access_key_id,
            aws_secret_access_key=settings.aws_secret_access_key,
            region_name=settings.aws_region
        )
        self.bucket_name = settings.s3_bucket_name
        self.executor = ThreadPoolExecutor(max_workers=settings.max_upload_workers)
        
        # Multipart upload configuration
        self.multipart_threshold = 100 * 1024 * 1024  # 100MB threshold
        self.multipart_chunksize = 50 * 1024 * 1024   # 50MB chunks

    def get_public_url(self, s3_key: str, content_type: str = None) -> str:
        """Generate a direct public URL for file access with CORS support for video files."""
        base_url = f"https://{self.bucket_name}.s3.{settings.aws_region}.amazonaws.com/{s3_key}"
        
        # For video files, use presigned URL to avoid CORB issues
        if content_type and content_type.startswith('video/'):
            return self.generate_presigned_url(s3_key, expires_in=86400, content_type=content_type) or base_url
        
        # For images, use direct URL (no CORB issues)
        return base_url

    def generate_presigned_url(self, s3_key: str, expires_in: int = 86400, content_type: str = None) -> Optional[str]:
        """Generate a presigned URL for file viewing with CORS support for video files."""
        try:
            params = {
                'Bucket': self.bucket_name,
                'Key': s3_key
            }
            
            # Add CORS headers for video files to enable inline viewing
            if content_type and content_type.startswith('video/'):
                params['ResponseContentType'] = content_type
                params['ResponseContentDisposition'] = 'inline'
                params['ResponseCacheControl'] = 'max-age=86400'
            
            url = self.s3_client.generate_presigned_url(
                'get_object',
                Params=params,
                ExpiresIn=expires_in
            )
            return url
        except ClientError as e:
            logger.error(f"Error generating presigned URL: {e}")
            return None

    # ============ DELETE METHODS ============
    
    async def object_exists(self, s3_key: str) -> bool:
        """Check if an object exists in S3."""
        try:
            loop = asyncio.get_event_loop()
            await loop.run_in_executor(
                self.executor,
                lambda: self.s3_client.head_object(
                    Bucket=self.bucket_name,
                    Key=s3_key
                )
            )
            return True
        except ClientError as e:
            if e.response['Error']['Code'] == '404':
                return False
            else:
                logger.error(f"Error checking object existence {s3_key}: {e}")
                raise
        except Exception as e:
            logger.error(f"Unexpected error checking object {s3_key}: {e}")
            raise

    async def delete_single_object(self, s3_key: str) -> bool:
        """Delete a single object from S3 after checking if it exists."""
        try:
            if not await self.object_exists(s3_key):
                logger.info(f"Object {s3_key} does not exist, skipping delete")
                return True
                
            loop = asyncio.get_event_loop()
            await loop.run_in_executor(
                self.executor,
                lambda: self.s3_client.delete_object(
                    Bucket=self.bucket_name,
                    Key=s3_key
                )
            )
            logger.info(f"Successfully deleted S3 object: {s3_key}")
            return True
            
        except Exception as e:
            logger.error(f"Failed to delete S3 object {s3_key}: {str(e)}")
            raise

    async def delete_file_by_s3_key(self, s3_key: str) -> bool:
        """Delete a specific file by its S3 key."""
        return await self.delete_single_object(s3_key)
    
    async def cleanup_failed_upload(self, s3_key: str, upload_id: str = None) -> None:
        """Clean up resources from a failed upload."""
        try:
            if upload_id:
                # Abort multipart upload
                loop = asyncio.get_event_loop()
                await loop.run_in_executor(
                    self.executor,
                    lambda: self.s3_client.abort_multipart_upload(
                        Bucket=self.bucket_name,
                        Key=s3_key,
                        UploadId=upload_id
                    )
                )
                logger.info(f"Aborted multipart upload {upload_id} for {s3_key}")
            else:
                # Try to delete the object if it exists
                if await self.object_exists(s3_key):
                    await self.delete_single_object(s3_key)
                    logger.info(f"Cleaned up failed upload: {s3_key}")
                    
        except Exception as e:
            logger.warning(f"Could not clean up failed upload {s3_key}: {e}")

    # ============ UPLOAD METHODS ============

    async def upload_file_streaming_multipart(self, file: UploadFile, s3_key: str, content_type: str = None) -> Optional[Dict]:
        """🔧 FIXED: Regular streaming multipart that doesn't get stuck."""
        upload_id = None
        try:
            if not content_type:
                content_type = mimetypes.guess_type(s3_key)[0] or 'application/octet-stream'
            
            # Initialize multipart upload
            loop = asyncio.get_event_loop()
            create_response = await loop.run_in_executor(
                self.executor,
                lambda: self.s3_client.create_multipart_upload(
                    Bucket=self.bucket_name,
                    Key=s3_key,
                    ContentType=content_type,
                    ContentDisposition='inline'
                )
            )
            upload_id = create_response['UploadId']
            logger.info(f"📤 MULTIPART UPLOAD: {upload_id[:8]}...")

            # Stream upload with smaller chunks
            part_size = 32 * 1024 * 1024  # 32MB chunks
            part_number = 1
            parts = []
            total_size = 0
            
            await file.seek(0)
            
            while True:
                part_data = await file.read(part_size)
                if not part_data:
                    break
                    
                chunk_size = len(part_data)
                total_size += chunk_size
                
                if total_size > settings.max_file_size:
                    await self.cleanup_failed_upload(s3_key, upload_id)
                    raise ValueError(f"File exceeds maximum size")
                
                # Upload part
                part_response = await loop.run_in_executor(
                    self.executor,
                    lambda: self.s3_client.upload_part(
                        Bucket=self.bucket_name,
                        Key=s3_key,
                        PartNumber=part_number,
                        UploadId=upload_id,
                        Body=part_data
                    )
                )
                
                parts.append({
                    'ETag': part_response['ETag'],
                    'PartNumber': part_number
                })
                
                if part_number % 5 == 0:
                    logger.info(f"📈 PROGRESS: Part {part_number}, {total_size/(1024**2):.1f}MB uploaded")
                
                part_number += 1

            # 🔧 FIX: Complete with timeout
            logger.info(f"🔄 COMPLETING: {len(parts)} parts...")
            
            await asyncio.wait_for(
                loop.run_in_executor(
                    self.executor,
                    lambda: self.s3_client.complete_multipart_upload(
                        Bucket=self.bucket_name,
                        Key=s3_key,
                        UploadId=upload_id,
                        MultipartUpload={'Parts': parts}
                    )
                ),
                timeout=180  # 3 minute timeout
            )

            logger.info(f"✅ MULTIPART COMPLETE: {total_size/(1024**2):.1f}MB")
            
            return {
                "original_filename": file.filename,
                "content_type": content_type,
                "size": total_size,
                "s3_key": s3_key,
                "s3_url": self.get_public_url(s3_key)
            }
            
        except asyncio.TimeoutError:
            logger.error("⏰ UPLOAD TIMEOUT: Completion took too long")
            if upload_id:
                await self.cleanup_failed_upload(s3_key, upload_id)
            return None
        except Exception as e:
            logger.error(f"❌ MULTIPART FAILED: {str(e)}")
            if upload_id:
                await self.cleanup_failed_upload(s3_key, upload_id)
            return None

    async def upload_file_streaming_smart(self, file: UploadFile, s3_key: str, content_type: str = None) -> Optional[Dict]:
        """Smart streaming upload - uses standard or multipart based on file size detection."""
        try:
            if not content_type:
                content_type = mimetypes.guess_type(s3_key)[0] or 'application/octet-stream'
            
            # Try to get file size more reliably
            file_size = 0
            original_position = 0
            
            # Store original position
            try:
                if hasattr(file.file, 'tell'):
                    original_position = file.file.tell()
            except:
                pass
                
            # Try multiple methods to get file size
            if hasattr(file, 'size') and file.size:
                file_size = file.size
            else:
                # Method 1: Try seeking to end
                try:
                    await file.seek(0, 2)  # Seek to end
                    if hasattr(file.file, 'tell'):
                        file_size = file.file.tell()
                    await file.seek(original_position)  # Reset position
                except Exception as e:
                    logger.warning(f"Could not determine file size via seek: {e}")
                    file_size = 0

            # Early size validation if we have a size
            if file_size > 0 and file_size > settings.max_file_size:
                raise ValueError(f"File size ({file_size / (1024*1024*1024):.2f}GB) exceeds maximum allowed size")

            # Decide upload method based on size
            if file_size > 0 and file_size > self.multipart_threshold:
                logger.info(f"File size {file_size / (1024*1024):.2f}MB exceeds threshold, using streaming multipart")
                return await self.upload_file_streaming_multipart(file, s3_key, content_type)
            else:
                logger.info(f"Using standard upload for file (estimated size: {file_size / (1024*1024):.2f}MB)")
                # For smaller files or unknown size, read into memory
                await file.seek(original_position)
                file_data = await file.read()
                
                # Final size check after reading
                actual_size = len(file_data)
                if actual_size > settings.max_file_size:
                    raise ValueError(f"File size ({actual_size / (1024*1024*1024):.2f}GB) exceeds maximum allowed size")
                    
                success = await self.upload_file_object(file_data, s3_key, content_type)
                
                if success:
                    return {
                        "original_filename": file.filename,
                        "content_type": content_type,
                        "size": actual_size,
                        "s3_key": s3_key,
                        "s3_url": self.get_public_url(s3_key)
                    }
                else:
                    return None
                        
        except Exception as e:
            logger.error(f"Error in smart streaming upload: {e}")
            return None

    async def upload_file_object(self, file_data: bytes, s3_key: str, content_type: str = None) -> bool:
        """Upload a bytes object to S3."""
        try:
            if not content_type:
                content_type = mimetypes.guess_type(s3_key)[0] or 'application/octet-stream'
            
            upload_params = {
                'Bucket': self.bucket_name,
                'Key': s3_key,
                'Body': file_data,
                'ContentType': content_type,
                'ContentDisposition': 'inline'
            }
            
            loop = asyncio.get_event_loop()
            await loop.run_in_executor(
                self.executor,
                lambda: self.s3_client.put_object(**upload_params)
            )
            
            file_size = len(file_data)
            logger.info(f"Standard upload completed: {s3_key} ({file_size / (1024*1024):.2f}MB)")
            return True
            
        except Exception as e:
            logger.error(f"Error uploading file to S3: {e}")
            return False

    # ============ LARGE VIDEO UPLOAD METHODS ============
    
    async def upload_large_video_to_capture(
        self, 
        file: UploadFile, 
        project_id: int, 
        capture_id: int, 
        file_type: str,
        file_size: int = None
    ) -> Optional[dict]:
        """Optimized upload method specifically for large videos (1GB+)."""
        
        if not file.filename:
            return None

        # Get actual file size if not provided
        if file_size is None:
            file_size = await self.get_upload_file_size(file)
        
        file_size_gb = file_size / (1024 * 1024 * 1024)
        logger.info(f"🚀 LARGE VIDEO UPLOAD: {file.filename} ({file_size_gb:.2f}GB)")

        # Validate file size
        if file_size > settings.max_file_size:
            raise ValueError(f"File size ({file_size_gb:.2f}GB) exceeds maximum allowed size")

        # Generate S3 key
        file_extension = os.path.splitext(file.filename)[1].lower()
        
        if file_extension in settings.insta360_video_extensions:
            subfolder = "videos"
            content_type = "video/mp4"
        else:
            raise ValueError("Only Insta360 video files are supported for large video upload")

        # Generate unique S3 key
        timestamp = int(time.time())
        original_name = os.path.splitext(file.filename)[0]
        safe_filename = re.sub(r'[^a-zA-Z0-9._-]', '_', original_name)
        s3_key = f"{settings.s3_prefix}{project_id}/captures/{capture_id}/{subfolder}/{safe_filename}_{timestamp}{file_extension}"

        try:
            # Start timing
            upload_start_time = time.time()
            
            # Ensure capture directory exists
            await self.create_capture_structure(project_id, capture_id)
            
            # Use optimized multipart upload for large videos
            upload_result = await self.upload_large_video_streaming_multipart(
                file, s3_key, content_type, file_size
            )
            
            if not upload_result:
                return None

            # Calculate timing
            total_upload_time = time.time() - upload_start_time
            actual_file_size = upload_result["size"]
            upload_speed_mbps = (actual_file_size / (1024*1024)) / total_upload_time if total_upload_time > 0 else 0
            
            logger.info(f"✅ LARGE VIDEO COMPLETE: {file.filename} in {total_upload_time:.2f}s ({upload_speed_mbps:.1f}MB/s)")
            
            return {
                "original_filename": file.filename,
                "content_type": content_type,
                "size": actual_file_size,
                "s3_key": s3_key,
                "s3_url": self.get_public_url(s3_key, content_type),
                "upload_time_seconds": round(total_upload_time, 2),
                "upload_speed_mbps": round(upload_speed_mbps, 2),
                "upload_method": "large_video_multipart",
                "parts_count": upload_result.get("parts_count", 0)
            }

        except Exception as e:
            logger.error(f"❌ LARGE VIDEO UPLOAD FAILED: {e}")
            return None

    async def upload_large_video_streaming_multipart(
        self, 
        file: UploadFile, 
        s3_key: str, 
        content_type: str = None,
        file_size: int = None
    ) -> Optional[Dict]:
        """🔧 FIXED: Large video streaming multipart that doesn't get stuck at 90%."""
        upload_id = None
        try:
            if not content_type:
                content_type = "video/mp4"
            
            # Calculate chunk size - SMALLER chunks for better progress
            if file_size and file_size > 2 * 1024 * 1024 * 1024:  # 2GB+
                chunk_size = 64 * 1024 * 1024   # 64MB chunks
            else:
                chunk_size = 32 * 1024 * 1024   # 32MB chunks
            
            logger.info(f"🔧 CHUNKING: {file_size/(1024**3):.2f}GB with {chunk_size/(1024**2):.0f}MB chunks")
            
            # Initialize multipart upload
            loop = asyncio.get_event_loop()
            create_response = await loop.run_in_executor(
                self.executor,
                lambda: self.s3_client.create_multipart_upload(
                    Bucket=self.bucket_name,
                    Key=s3_key,
                    ContentType=content_type,
                    ContentDisposition='inline'
                )
            )
            upload_id = create_response['UploadId']
            
            # Upload parts with better progress tracking
            part_number = 1
            parts = []
            total_size = 0
            await file.seek(0)
            start_time = time.time()
            
            while True:
                # Read chunk
                part_data = await file.read(chunk_size)
                if not part_data:
                    logger.info(f"📋 READING COMPLETE: {part_number-1} parts, {total_size/(1024**3):.2f}GB")
                    break
                    
                chunk_size_actual = len(part_data)
                total_size += chunk_size_actual
                
                # Upload part
                part_response = await loop.run_in_executor(
                    self.executor,
                    lambda: self.s3_client.upload_part(
                        Bucket=self.bucket_name,
                        Key=s3_key,
                        PartNumber=part_number,
                        UploadId=upload_id,
                        Body=part_data
                    )
                )
                
                parts.append({
                    'ETag': part_response['ETag'],
                    'PartNumber': part_number
                })
                
                # 🔧 FIX: Better progress calculation (cap at 85% until completion)
                if file_size > 0:
                    progress = (total_size / file_size * 85)  # Cap at 85% during upload
                    if part_number % 3 == 0:  # Log every 3 parts
                        logger.info(f"📈 UPLOAD PROGRESS: Part {part_number}, {progress:.1f}% ({total_size/(1024**3):.2f}GB)")
                
                part_number += 1
            
            # 🔧 FIX: Completion with timeout and better logging
            logger.info(f"🔄 FINALIZING UPLOAD: {len(parts)} parts - This may take 1-2 minutes...")
            completion_start = time.time()
            
            try:
                # Add timeout to completion
                await asyncio.wait_for(
                    loop.run_in_executor(
                        self.executor,
                        lambda: self.s3_client.complete_multipart_upload(
                            Bucket=self.bucket_name,
                            Key=s3_key,
                            UploadId=upload_id,
                            MultipartUpload={'Parts': parts}
                        )
                    ),
                    timeout=300  # 5 minute timeout for completion
                )
            except asyncio.TimeoutError:
                logger.error("⏰ COMPLETION TIMEOUT: Upload completion took too long")
                await self.cleanup_failed_upload(s3_key, upload_id)
                return None
            
            completion_time = time.time() - completion_start
            total_time = time.time() - start_time
            
            logger.info(f"✅ UPLOAD COMPLETE: {total_size/(1024**3):.2f}GB in {total_time:.1f}s (completion: {completion_time:.1f}s)")
            
            return {
                "original_filename": file.filename,
                "content_type": content_type,
                "size": total_size,
                "s3_key": s3_key,
                "s3_url": self.get_public_url(s3_key, content_type),
                "parts_count": len(parts),
                "upload_time_seconds": total_time,
                "completion_time_seconds": completion_time
            }
            
        except Exception as e:
            logger.error(f"❌ LARGE UPLOAD FAILED: {str(e)}")
            if upload_id:
                await self.cleanup_failed_upload(s3_key, upload_id)
            return None

    # ============ DIRECTORY MANAGEMENT ============

    async def create_project_structure(self, project_id: int) -> str:
        """Create the S3 directory structure for a new project."""
        project_path = f"{settings.s3_prefix}{project_id}"
        
        directories = [
            f"{project_path}/",
            f"{project_path}/captures/",
            f"{project_path}/floor_plans/",
            f"{project_path}/exports/"
        ]
        
        try:
            for directory in directories:
                await self.upload_file_object(b"", directory + ".keep", "text/plain")
                logger.info(f"Created project directory: {directory}")
            
            logger.info(f"Successfully created S3 structure for project {project_id}")
            return project_path
            
        except Exception as e:
            logger.error(f"Failed to create S3 project structure for project {project_id}: {e}")
            raise

    async def delete_project_directory(self, project_id: int) -> bool:
        """Delete entire project directory from S3."""
        try:
            project_prefix = f"{settings.s3_prefix}{project_id}/"
            
            # List all objects with this prefix
            response = await asyncio.get_event_loop().run_in_executor(
                self.executor,
                lambda: self.s3_client.list_objects_v2(
                    Bucket=self.bucket_name,
                    Prefix=project_prefix
                )
            )
            
            if 'Contents' in response:
                # Delete all objects
                objects_to_delete = [{'Key': obj['Key']} for obj in response['Contents']]
                
                if objects_to_delete:
                    await asyncio.get_event_loop().run_in_executor(
                        self.executor,
                        lambda: self.s3_client.delete_objects(
                            Bucket=self.bucket_name,
                            Delete={'Objects': objects_to_delete}
                        )
                    )
                    logger.info(f"Deleted {len(objects_to_delete)} objects from project {project_id}")
            
            return True
            
        except Exception as e:
            logger.error(f"Failed to delete project directory {project_id}: {e}")
            return False

    async def delete_multiple_objects(self, s3_keys: List[str]) -> bool:
        """Delete multiple objects from S3."""
        try:
            if not s3_keys:
                return True
                
            objects_to_delete = [{'Key': key} for key in s3_keys]
            
            await asyncio.get_event_loop().run_in_executor(
                self.executor,
                lambda: self.s3_client.delete_objects(
                    Bucket=self.bucket_name,
                    Delete={'Objects': objects_to_delete}
                )
            )
            
            logger.info(f"Successfully deleted {len(s3_keys)} objects from S3")
            return True
            
        except Exception as e:
            logger.error(f"Failed to delete multiple objects: {e}")
            return False
            
    async def create_capture_structure(self, project_id: int, capture_id: int) -> str:
        """Create the S3 directory structure for a new capture."""
        capture_path = f"{settings.s3_prefix}{project_id}/captures/{capture_id}"
        
        directories = [
            f"{capture_path}/",
            f"{capture_path}/images/",
            f"{capture_path}/videos/"
        ]
        
        for directory in directories:
            try:
                await self.upload_file_object(b"", directory + ".keep")
            except Exception as e:
                logger.warning(f"Could not create capture directory marker {directory}: {e}")
        
        return capture_path

    # ============ MAIN UPLOAD METHODS ============

    async def upload_file_to_capture(self, file: UploadFile, project_id: int, capture_id: int, file_type: str) -> Optional[dict]:
        """Upload a file to a specific capture in S3 with streaming multipart support."""
        
        if not file.filename:
            return None

        # Determine file type and subfolder - ONLY INSTA360 FILES ALLOWED
        file_extension = os.path.splitext(file.filename)[1].lower()
        
        # Check if it's an Insta360 file by extension
        if file_extension in settings.insta360_photo_extensions:
            subfolder = "images"
            content_type = "image/jpeg"
        elif file_extension in settings.insta360_video_extensions:
            subfolder = "videos" 
            content_type = "video/mp4"
        else:
            raise ValueError(f"Only Insta360 files are allowed. Unsupported file extension: {file_extension}")

        # Generate S3 key
        timestamp = int(time.time())
        original_name = os.path.splitext(file.filename)[0]
        file_extension = os.path.splitext(file.filename)[1]
        safe_filename = re.sub(r'[^a-zA-Z0-9._-]', '_', original_name)
        s3_key = f"{settings.s3_prefix}{project_id}/captures/{capture_id}/{subfolder}/{safe_filename}_{timestamp}{file_extension}"

        try:
            # Start timing the upload process
            upload_start_time = time.time()
            
            # Ensure capture directory exists
            await self.create_capture_structure(project_id, capture_id)
            
            logger.info(f"📤 STARTING UPLOAD: {file.filename}")
            
            # Use smart streaming upload (automatically chooses method)
            upload_result = await self.upload_file_streaming_smart(file, s3_key, content_type)
            
            if not upload_result:
                return None

            actual_file_size = upload_result["size"]
            public_url = self.get_public_url(s3_key)
            total_upload_time = time.time() - upload_start_time
            
            # Log upload performance
            file_size_mb = actual_file_size / (1024 * 1024)
            upload_speed_mbps = file_size_mb / total_upload_time if total_upload_time > 0 else 0
            upload_method = "streaming_multipart" if actual_file_size > self.multipart_threshold else "standard"
            
            logger.info(f"✅ UPLOAD COMPLETE: {file.filename} ({file_size_mb:.2f}MB) in {total_upload_time:.2f}s [{upload_method}]")
            
            return {
                "original_filename": file.filename,
                "content_type": content_type,
                "size": actual_file_size,
                "s3_key": s3_key,
                "s3_url": public_url,
                "upload_time_seconds": round(total_upload_time, 2),
                "upload_speed_mbps": round(upload_speed_mbps, 2)
            }

        except Exception as e:
            logger.error(f"❌ UPLOAD FAILED: {e}")
            return None
    
    # ============ DOWNLOAD METHODS ============
    
    async def download_file_to_local(self, s3_key: str, local_path: str) -> bool:
        """
        🔧 FIXED: Download a file from S3 to local storage.
        
        Args:
            s3_key: S3 key of the file to download
            local_path: Local path where to save the file
            
        Returns:
            bool: True if download successful, False otherwise
        """
        try:
            # Ensure directory exists
            os.makedirs(os.path.dirname(local_path), exist_ok=True)
            
            logger.info(f"📥 DOWNLOADING: {s3_key} to {local_path}")
            
            # Download file using boto3
            loop = asyncio.get_event_loop()
            await loop.run_in_executor(
                self.executor,
                lambda: self.s3_client.download_file(
                    self.bucket_name,
                    s3_key,
                    local_path
                )
            )
            
            # Verify file was downloaded
            if os.path.exists(local_path):
                file_size = os.path.getsize(local_path)
                logger.info(f"✅ DOWNLOAD COMPLETE: {s3_key} ({file_size / (1024*1024):.2f}MB)")
                return True
            else:
                logger.error(f"❌ DOWNLOAD FAILED: File not found at {local_path}")
                return False
                
        except Exception as e:
            logger.error(f"❌ DOWNLOAD ERROR: {s3_key} - {str(e)}")
            return False

    async def get_upload_file_size(self, file: UploadFile) -> int:
        """Get file size more reliably from UploadFile."""
        try:
            # Store original position
            original_position = 0
            try:
                if hasattr(file.file, 'tell'):
                    original_position = file.file.tell()
            except:
                pass
            
            # Method 1: Check if size is available directly
            if hasattr(file, 'size') and file.size is not None and file.size > 0:
                return file.size
            
            # Method 2: Try seeking to end to get size
            try:
                await file.seek(0, 2)  # Seek to end
                if hasattr(file.file, 'tell'):
                    file_size = file.file.tell()
                    await file.seek(original_position)  # Reset position
                    if file_size > 0:
                        return file_size
            except Exception as e:
                logger.warning(f"Could not determine file size via seek: {e}")
                await file.seek(original_position)
            
            # Fallback: assume 0 (will be handled by upload method)
            logger.warning("Could not determine file size, defaulting to 0")
            return 0
            
        except Exception as e:
            logger.error(f"Error getting file size: {e}")
            return 0

# Create global instance
s3_manager = S3Manager()