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
        self.multipart_threshold = 100 * 1024 * 1024  # 100MB threshold (reduced for better streaming)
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

    # ============ DELETE METHODS FOR CASCADE OPERATIONS ============
    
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
            # Check if object exists first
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

    async def delete_multiple_objects(self, s3_keys: List[str]) -> bool:
        """Delete multiple objects from S3 efficiently using batch delete."""
        if not s3_keys:
            return True
            
        try:
            # Filter out empty keys
            valid_keys = [key for key in s3_keys if key and key.strip()]
            if not valid_keys:
                logger.info("No valid S3 keys to delete")
                return True
            
            # S3 batch delete can handle up to 1000 objects at once
            for i in range(0, len(valid_keys), 1000):
                batch = valid_keys[i:i+1000]
                delete_objects = [{'Key': key} for key in batch]
                
                loop = asyncio.get_event_loop()
                response = await loop.run_in_executor(
                    self.executor,
                    lambda: self.s3_client.delete_objects(
                        Bucket=self.bucket_name,
                        Delete={'Objects': delete_objects}
                    )
                )
                
                # Check for errors in the response
                if 'Errors' in response and response['Errors']:
                    error_keys = [error['Key'] for error in response['Errors']]
                    logger.error(f"Failed to delete S3 objects: {error_keys}")
                    return False
                    
            logger.info(f"Successfully deleted {len(valid_keys)} S3 objects")
            return True
            
        except Exception as e:
            logger.error(f"S3 batch delete failed: {str(e)}")
            raise

    async def delete_project_directory(self, project_id: int) -> bool:
        """Delete entire project directory structure from S3."""
        try:
            prefix = f"{settings.s3_prefix}{project_id}/"
            
            loop = asyncio.get_event_loop()
            objects_to_delete = []
            
            # Use paginator to handle large directories
            continuation_token = None
            while True:
                params = {
                    'Bucket': self.bucket_name,
                    'Prefix': prefix
                }
                if continuation_token:
                    params['ContinuationToken'] = continuation_token
                    
                response = await loop.run_in_executor(
                    self.executor,
                    lambda: self.s3_client.list_objects_v2(**params)
                )
                
                if 'Contents' in response:
                    objects_to_delete.extend([obj['Key'] for obj in response['Contents']])
                
                if not response.get('IsTruncated'):
                    break
                    
                continuation_token = response.get('NextContinuationToken')
            
            # Delete all objects in batches
            if objects_to_delete:
                success = await self.delete_multiple_objects(objects_to_delete)
                logger.info(f"Deleted project directory {project_id} with {len(objects_to_delete)} objects")
                return success
                
            logger.info(f"No objects found for project directory {project_id}")
            return True
            
        except Exception as e:
            logger.error(f"Failed to delete project directory {project_id}: {str(e)}")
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
        """True streaming multipart upload - doesn't load entire file into memory."""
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
                    ContentDisposition='inline',
                    CacheControl='max-age=86400'
                )
            )
            upload_id = create_response['UploadId']
            logger.info(f"Streaming multipart upload initiated: {upload_id}")

            # Stream file in chunks and upload parts
            part_size = self.multipart_chunksize  # 50MB chunks
            part_number = 1
            parts = []
            total_size = 0
            
            # Reset file position to start
            await file.seek(0)
            
            while True:
                # Read one chunk
                part_data = await file.read(part_size)
                if not part_data:
                    break
                    
                chunk_size = len(part_data)
                total_size += chunk_size
                
                # Check if this exceeds max file size
                if total_size > settings.max_file_size:
                    # Abort upload
                    await self.cleanup_failed_upload(s3_key, upload_id)
                    raise ValueError(f"File size exceeds maximum allowed size of {settings.max_file_size} bytes")
                
                # Upload this part
                try:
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
                    
                    logger.debug(f"Uploaded part {part_number}: {chunk_size / (1024*1024):.2f}MB")
                    part_number += 1
                    
                except Exception as e:
                    logger.error(f"Error uploading part {part_number}: {e}")
                    await self.cleanup_failed_upload(s3_key, upload_id)
                    return None

            # Complete multipart upload
            await loop.run_in_executor(
                self.executor,
                lambda: self.s3_client.complete_multipart_upload(
                    Bucket=self.bucket_name,
                    Key=s3_key,
                    UploadId=upload_id,
                    MultipartUpload={'Parts': parts}
                )
            )

            logger.info(f"Streaming multipart upload completed: {s3_key} ({total_size / (1024*1024):.2f}MB)")
            
            return {
                "original_filename": file.filename,
                "content_type": content_type,
                "size": total_size,
                "s3_key": s3_key,
                "s3_url": self.get_public_url(s3_key)
            }
            
        except Exception as e:
            logger.error(f"Error in streaming multipart upload: {e}")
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
                raise ValueError(f"File size ({file_size / (1024*1024*1024):.2f}GB) exceeds maximum allowed size of {settings.max_file_size / (1024*1024*1024):.2f}GB")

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

    async def upload_file_object_multipart(self, file_data: bytes, s3_key: str, content_type: str = None, original_filename: str = None) -> Optional[Dict]:
        """Upload large files using multipart upload for better performance and reliability."""
        upload_id = None
        try:
            # Initialize multipart upload
            loop = asyncio.get_event_loop()
            
            # Prepare upload parameters
            upload_params = {
                'Bucket': self.bucket_name,
                'Key': s3_key,
                'ContentType': content_type,
                'CacheControl': 'max-age=86400'
            }
            
            # Set content disposition for proper viewing behavior
            if content_type and content_type.startswith('video/'):
                # Videos should be viewable inline, not downloaded
                upload_params['ContentDisposition'] = 'inline'
                # Add CORS headers as metadata for video streaming
                upload_params['Metadata'] = {
                    'Access-Control-Allow-Origin': '*',
                    'Access-Control-Allow-Methods': 'GET, HEAD',
                    'Access-Control-Allow-Headers': '*'
                }
            elif content_type and content_type.startswith('image/'):
                # Images can be displayed inline
                upload_params['ContentDisposition'] = 'inline'
            else:
                upload_params['ContentDisposition'] = 'inline'
            
            create_response = await loop.run_in_executor(
                self.executor,
                lambda: self.s3_client.create_multipart_upload(**upload_params)
            )
            upload_id = create_response['UploadId']
            logger.info(f"Multipart upload initiated: {upload_id}")

            # Calculate number of parts
            file_size = len(file_data)
            part_size = self.multipart_chunksize
            total_parts = math.ceil(file_size / part_size)

            # Upload parts concurrently
            parts = []
            upload_tasks = []

            for part_number in range(1, total_parts + 1):
                start = (part_number - 1) * part_size
                end = min(start + part_size, file_size)
                part_data = file_data[start:end]

                task = self._upload_part(part_data, s3_key, upload_id, part_number)
                upload_tasks.append(task)

            # Wait for all parts to complete
            part_results = await asyncio.gather(*upload_tasks, return_exceptions=True)

            # Check for errors and collect part info
            for i, result in enumerate(part_results):
                if isinstance(result, Exception):
                    logger.error(f"Error uploading part {i+1}: {result}")
                    await self.cleanup_failed_upload(s3_key, upload_id)
                    return None
                else:
                    parts.append(result)

            # Complete multipart upload
            await loop.run_in_executor(
                self.executor,
                lambda: self.s3_client.complete_multipart_upload(
                    Bucket=self.bucket_name,
                    Key=s3_key,
                    UploadId=upload_id,
                    MultipartUpload={'Parts': parts}
                )
            )

            logger.info(f"Multipart upload completed successfully: {s3_key}")
            file_size = len(file_data)
            return {
                "original_filename": original_filename or s3_key.split('/')[-1],
                "content_type": content_type,
                "size": file_size,
                "s3_key": s3_key,
                "s3_url": self.get_public_url(s3_key)
            }
        except Exception as e:
            logger.error(f"Error in multipart upload: {e}")
            if upload_id:
                await self.cleanup_failed_upload(s3_key, upload_id)
            return None

    async def _upload_part(self, part_data: bytes, s3_key: str, upload_id: str, part_number: int) -> dict:
        """Upload a single part of a multipart upload."""
        loop = asyncio.get_event_loop()
        
        response = await loop.run_in_executor(
            self.executor,
            lambda: self.s3_client.upload_part(
                Bucket=self.bucket_name,
                Key=s3_key,
                PartNumber=part_number,
                UploadId=upload_id,
                Body=part_data
            )
        )
        
        return {
            'ETag': response['ETag'],
            'PartNumber': part_number
        }

    async def upload_file_object(self, file_data: bytes, s3_key: str, content_type: str = None) -> bool:
        """Upload a bytes object to S3 with automatic multipart for large files."""
        try:
            # Default content type if not provided
            if not content_type:
                content_type = mimetypes.guess_type(s3_key)[0] or 'application/octet-stream'
            
            file_size = len(file_data)
            
            # Use multipart upload for large files
            if file_size > self.multipart_threshold:
                logger.info(f"File size {file_size / (1024*1024):.2f}MB exceeds threshold, using multipart upload")
                result = await self.upload_file_object_multipart(file_data, s3_key, content_type)
                return result is not None
            
            # Use standard upload for smaller files
            upload_params = {
                'Bucket': self.bucket_name,
                'Key': s3_key,
                'Body': file_data,
                'ContentType': content_type,
                'CacheControl': 'max-age=86400'
            }
            
            # Set content disposition for proper viewing behavior
            if content_type and content_type.startswith('video/'):
                # Videos should be viewable inline, not downloaded
                upload_params['ContentDisposition'] = 'inline'
                # Add CORS headers as metadata for video streaming
                upload_params['Metadata'] = {
                    'Access-Control-Allow-Origin': '*',
                    'Access-Control-Allow-Methods': 'GET, HEAD',
                    'Access-Control-Allow-Headers': '*'
                }
            elif content_type and content_type.startswith('image/'):
                # Images can be displayed inline
                upload_params['ContentDisposition'] = 'inline'
            else:
                upload_params['ContentDisposition'] = 'inline'
            
            loop = asyncio.get_event_loop()
            await loop.run_in_executor(
                self.executor,
                lambda: self.s3_client.put_object(**upload_params)
            )
            logger.info(f"Standard upload completed: {s3_key} ({file_size / (1024*1024):.2f}MB)")
            return True
            
        except Exception as e:
            logger.error(f"Error uploading file to S3: {e}")
            return False

    # ============ DIRECTORY MANAGEMENT ============

    async def create_project_structure(self, project_id: int) -> str:
        """Create the S3 directory structure for a new project."""
        base_path = f"{settings.s3_prefix}{project_id}"
        
        # Create empty objects to represent directories
        directories = [
            f"{base_path}/",
            f"{base_path}/captures/"
        ]
        
        for directory in directories:
            try:
                await self.upload_file_object(b"", directory + ".keep")
            except Exception as e:
                logger.warning(f"Could not create directory marker {directory}: {e}")
        
        return base_path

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
        """Upload a file to a specific capture in S3 with TRUE streaming multipart support."""
        
        if not file.filename:
            return None

        # Determine file type and subfolder - ONLY INSTA360 FILES ALLOWED
        file_extension = os.path.splitext(file.filename)[1].lower()
        
        # Check if it's an Insta360 file by extension - ONLY THESE ARE ALLOWED
        if file_extension in settings.insta360_photo_extensions:
            subfolder = "images"
            content_type = "image/jpeg"  # Set proper content type for .insp photos
        elif file_extension in settings.insta360_video_extensions:
            subfolder = "videos" 
            content_type = "video/mp4"  # Set proper content type for .insv videos for inline viewing
        else:
            raise ValueError(f"Only Insta360 files are allowed. Unsupported file extension: {file_extension}. Only .insp and .insv files are accepted.")

        # Generate S3 key for capture-based structure with original filename + timestamp
        timestamp = int(time.time())
        original_name = os.path.splitext(file.filename)[0]
        file_extension = os.path.splitext(file.filename)[1]
        # Clean filename: remove special characters, keep only alphanumeric, dots, hyphens, underscores
        safe_filename = re.sub(r'[^a-zA-Z0-9._-]', '_', original_name)
        s3_key = f"{settings.s3_prefix}{project_id}/captures/{capture_id}/{subfolder}/{safe_filename}_{timestamp}{file_extension}"

        try:
            # Start timing the upload process
            upload_start_time = time.time()
            
            # Ensure capture directory exists
            await self.create_capture_structure(project_id, capture_id)
            
            logger.info(f"Starting streaming upload: {file.filename}")
            
            # Time the actual S3 upload
            s3_upload_start = time.time()
            
            # Use smart streaming upload (automatically chooses method)
            upload_result = await self.upload_file_streaming_smart(file, s3_key, content_type)
            
            s3_upload_time = time.time() - s3_upload_start
            
            if not upload_result:
                return None

            actual_file_size = upload_result["size"]

            # Generate public URL (clean and short)
            public_url = self.get_public_url(s3_key)
            
            # Calculate total upload time
            total_upload_time = time.time() - upload_start_time
            
            # Log upload performance
            file_size_mb = actual_file_size / (1024 * 1024)
            upload_speed_mbps = file_size_mb / s3_upload_time if s3_upload_time > 0 else 0
            upload_method = "streaming_multipart" if actual_file_size > self.multipart_threshold else "standard"
            
            logger.info(f"Upload completed: {file.filename} ({file_size_mb:.2f}MB) in {total_upload_time:.2f}s (S3: {s3_upload_time:.2f}s, {upload_speed_mbps:.2f}MB/s) [{upload_method}]")
            
            return {
                "original_filename": file.filename,
                "content_type": content_type,
                "size": actual_file_size,
                "s3_key": s3_key,
                "s3_url": public_url,
                "upload_time_seconds": round(total_upload_time, 2),
                "s3_upload_time_seconds": round(s3_upload_time, 2),
                "upload_speed_mbps": round(upload_speed_mbps, 2)
            }

        except Exception as e:
            logger.error(f"Error uploading file: {e}")
            return None

    async def list_project_directories(self, project_id: int) -> List[Dict[str, str]]:
        """List all directories for a project in S3."""
        base_path = f"{settings.s3_prefix}{project_id}"
        
        directories = [
            {
                "name": "Captures",
                "path": f"{base_path}/captures/",
                "type": "captures",
                "project_id": project_id
            }
        ]
        
        try:
            for directory in directories:
                response = await asyncio.get_event_loop().run_in_executor(
                    self.executor,
                    lambda: self.s3_client.list_objects_v2(
                        Bucket=self.bucket_name,
                        Prefix=directory["path"],
                        MaxKeys=1
                    )
                )
                
                if 'Contents' not in response:
                    await self.upload_file_object(b"", directory["path"] + ".keep")
            
            return directories
        except Exception as e:
            logger.error(f"Error listing directories: {e}")
            raise e
    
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
                logger.debug(f"File size from attribute: {file.size / (1024*1024):.2f}MB")
                return file.size
            
            # Method 2: Try seeking to end to get size
            try:
                await file.seek(0, 2)  # Seek to end
                if hasattr(file.file, 'tell'):
                    file_size = file.file.tell()
                    await file.seek(original_position)  # Reset position
                    if file_size > 0:
                        logger.debug(f"File size from seek: {file_size / (1024*1024):.2f}MB")
                        return file_size
            except Exception as e:
                logger.warning(f"Could not determine file size via seek: {e}")
                await file.seek(original_position)
            
            # Method 3: Read a small chunk to estimate if file is very large
            try:
                await file.seek(0)
                chunk = await file.read(1024 * 1024)  # Read 1MB
                if len(chunk) == 1024 * 1024:  # If chunk is full 1MB, file is at least 1MB
                    # Try to read more to get better estimate
                    remaining = await file.read()
                    total_size = len(chunk) + len(remaining)
                    await file.seek(original_position)
                    logger.debug(f"File size from reading: {total_size / (1024*1024):.2f}MB")
                    return total_size
                else:
                    # Small file, return actual size
                    await file.seek(original_position)
                    logger.debug(f"Small file size: {len(chunk) / (1024*1024):.2f}MB")
                    return len(chunk)
            except Exception as e:
                logger.warning(f"Could not read file for size estimation: {e}")
                await file.seek(original_position)
            
            # Fallback: assume 0 (will be handled by upload method)
            logger.warning("Could not determine file size, defaulting to 0")
            return 0
            
        except Exception as e:
            logger.error(f"Error getting file size: {e}")
            return 0

    # 🔧 NEW: Download method for processing
    async def download_file_to_local(self, s3_key: str, local_path: str) -> bool:
        """
        Download a file from S3 to local storage.
        
        Args:
            s3_key: S3 key of the file to download
            local_path: Local path where to save the file
            
        Returns:
            bool: True if download successful, False otherwise
        """
        try:
            # Ensure directory exists
            os.makedirs(os.path.dirname(local_path), exist_ok=True)
            
            logger.info(f"Downloading {s3_key} to {local_path}")
            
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
                logger.info(f"Successfully downloaded {s3_key} ({file_size / (1024*1024):.2f}MB)")
                return True
            else:
                logger.error(f"Download completed but file not found at {local_path}")
                return False
                
        except Exception as e:
            logger.error(f"Error downloading {s3_key}: {str(e)}")
            return False

    # ============ ENHANCED LARGE VIDEO UPLOAD METHOD ============
    
    async def upload_large_video_to_capture(
        self, 
        file: UploadFile, 
        project_id: int, 
        capture_id: int, 
        file_type: str,
        file_size: int = None
    ) -> Optional[dict]:
        """
        Optimized upload method specifically for large videos (500MB+).
        Uses chunked multipart upload with optimized chunk sizes and concurrent uploads.
        """
        
        if not file.filename:
            return None

        # Get actual file size if not provided
        if file_size is None:
            file_size = await self.get_upload_file_size(file)
        
        file_size_mb = file_size / (1024 * 1024)
        file_size_gb = file_size / (1024 * 1024 * 1024)
        
        logger.info(f"Starting large video upload: {file.filename} ({file_size_gb:.2f}GB)")

        # Validate file size
        if file_size > settings.max_file_size:
            raise ValueError(f"File size ({file_size_gb:.2f}GB) exceeds maximum allowed size of {settings.max_file_size / (1024*1024*1024):.2f}GB")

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
            # Start timing the upload process
            upload_start_time = time.time()
            
            # Ensure capture directory exists
            await self.create_capture_structure(project_id, capture_id)
            
            logger.info(f"Starting optimized large video upload: {file.filename}")
            
            # Time the actual S3 upload
            s3_upload_start = time.time()
            
            # Use optimized multipart upload for large videos
            upload_result = await self.upload_large_video_streaming_multipart(
                file, s3_key, content_type, file_size
            )
            
            s3_upload_time = time.time() - s3_upload_start
            
            if not upload_result:
                return None

            actual_file_size = upload_result["size"]

            # Generate public URL optimized for video streaming
            public_url = self.get_public_url(s3_key, content_type)
            
            # Calculate total upload time
            total_upload_time = time.time() - upload_start_time
            
            # Log upload performance
            upload_speed_mbps = file_size_mb / s3_upload_time if s3_upload_time > 0 else 0
            
            logger.info(f"Large video upload completed: {file.filename} ({file_size_gb:.2f}GB) in {total_upload_time:.2f}s (S3: {s3_upload_time:.2f}s, {upload_speed_mbps:.2f}MB/s)")
            
            return {
                "original_filename": file.filename,
                "content_type": content_type,
                "size": actual_file_size,
                "s3_key": s3_key,
                "s3_url": public_url,
                "upload_time_seconds": round(total_upload_time, 2),
                "s3_upload_time_seconds": round(s3_upload_time, 2),
                "upload_speed_mbps": round(upload_speed_mbps, 2),
                "upload_method": "large_video_multipart",
                "parts_count": upload_result.get("parts_count", 0),
                "chunk_size_mb": upload_result.get("chunk_size_mb", 0)
            }

        except Exception as e:
            logger.error(f"Error uploading large video: {e}")
            return None

    # ============ OPTIMIZED STREAMING MULTIPART FOR LARGE VIDEOS ============
    

    async def upload_large_video_streaming_multipart(
        self, 
        file: UploadFile, 
        s3_key: str, 
        content_type: str = None,
        file_size: int = None
    ) -> Optional[Dict]:
        """
        Optimized streaming multipart upload specifically for large videos.
        Features:
        - Enhanced chunk tracking and logging
        - Larger chunk sizes for better throughput
        - Progress tracking with detailed chunk information
        """
        upload_id = None
        try:
            if not content_type:
                content_type = mimetypes.guess_type(s3_key)[0] or 'video/mp4'
            
            # Calculate optimal chunk size for large videos
            if file_size and file_size > 500 * 1024 * 1024:  # 500MB+
                optimal_chunk_size = 100 * 1024 * 1024  # 100MB chunks
                if file_size / optimal_chunk_size > 9000:
                    optimal_chunk_size = (file_size + 9000 - 1) // 9000
                    optimal_chunk_size = ((optimal_chunk_size + 1024*1024 - 1) // (1024*1024)) * 1024*1024
            else:
                optimal_chunk_size = self.multipart_chunksize  # Default 50MB
            
            # 📊 LOG: Chunking strategy
            estimated_parts = math.ceil(file_size / optimal_chunk_size) if file_size > 0 else "unknown"
            logger.info(f"🔧 CHUNKING STRATEGY: File={file_size / (1024*1024):.1f}MB, ChunkSize={optimal_chunk_size / (1024*1024):.0f}MB, EstimatedParts={estimated_parts}")
            
            # Initialize multipart upload
            loop = asyncio.get_event_loop()
            create_response = await loop.run_in_executor(
                self.executor,
                lambda: self.s3_client.create_multipart_upload(
                    Bucket=self.bucket_name,
                    Key=s3_key,
                    ContentType=content_type,
                    ContentDisposition='inline',
                    CacheControl='max-age=86400',
                    Metadata={
                        'Access-Control-Allow-Origin': '*',
                        'Access-Control-Allow-Methods': 'GET, HEAD, OPTIONS',
                        'Access-Control-Allow-Headers': '*',
                        'Content-Type': content_type
                    }
                )
            )
            upload_id = create_response['UploadId']
            
            # 📊 LOG: Upload session started
            logger.info(f"🚀 MULTIPART UPLOAD STARTED: UploadID={upload_id[:8]}..., Target={s3_key.split('/')[-1]}")

            # Stream file in optimized chunks and upload parts
            part_size = optimal_chunk_size
            part_number = 1
            parts = []
            total_size = 0
            
            # Reset file position to start
            await file.seek(0)
            
            # Upload with enhanced progress tracking
            start_time = time.time()
            last_progress_time = start_time
            chunk_times = []  # Track individual chunk upload times
            
            while True:
                # 📊 LOG: Starting chunk read
                chunk_read_start = time.time()
                logger.debug(f"📖 READING CHUNK {part_number}: Attempting to read {part_size / (1024*1024):.0f}MB...")
                
                # Read one chunk
                part_data = await file.read(part_size)
                if not part_data:
                    logger.info(f"✅ CHUNK READING COMPLETE: Reached end of file after {part_number-1} chunks")
                    break
                    
                chunk_size = len(part_data)
                total_size += chunk_size
                chunk_read_time = time.time() - chunk_read_start
                
                # 📊 LOG: Chunk read details
                logger.info(f"📦 CHUNK {part_number} READ: Size={chunk_size / (1024*1024):.2f}MB, ReadTime={chunk_read_time:.2f}s, TotalProgress={total_size / (1024*1024):.1f}MB")
                
                # Check file size limit
                if total_size > settings.max_file_size:
                    await self.cleanup_failed_upload(s3_key, upload_id)
                    raise ValueError(f"File size exceeds maximum allowed size of {settings.max_file_size} bytes")
                
                # Upload this part with detailed tracking
                try:
                    part_upload_start = time.time()
                    logger.debug(f"⬆️  UPLOADING CHUNK {part_number}: Starting S3 upload...")
                    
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
                    part_upload_time = time.time() - part_upload_start
                    chunk_times.append(part_upload_time)
                    
                    parts.append({
                        'ETag': part_response['ETag'],
                        'PartNumber': part_number
                    })
                    
                    # Calculate chunk upload speed
                    chunk_speed_mbps = (chunk_size / (1024*1024)) / part_upload_time if part_upload_time > 0 else 0
                    
                    # 📊 LOG: Chunk upload completed
                    logger.info(f"✅ CHUNK {part_number} UPLOADED: {chunk_size / (1024*1024):.2f}MB in {part_upload_time:.2f}s ({chunk_speed_mbps:.1f}MB/s) ETag={part_response['ETag'][:10]}...")
                    
                    # Enhanced progress logging (every 5 parts, every 20 seconds, or significant milestones)
                    current_time = time.time()
                    should_log_progress = (
                        part_number % 5 == 0 or  # Every 5 chunks
                        (current_time - last_progress_time) > 20 or  # Every 20 seconds
                        part_number == 1 or  # First chunk
                        (file_size > 0 and total_size / file_size > 0.25 and part_number <= 5) or  # 25% milestone
                        (file_size > 0 and total_size / file_size > 0.5 and total_size / file_size < 0.55) or  # 50% milestone
                        (file_size > 0 and total_size / file_size > 0.75 and total_size / file_size < 0.8)  # 75% milestone
                    )
                    
                    if should_log_progress:
                        progress_percent = (total_size / file_size * 100) if file_size > 0 else 0
                        elapsed_time = current_time - start_time
                        avg_speed_mbps = (total_size / (1024*1024)) / elapsed_time if elapsed_time > 0 else 0
                        
                        # Calculate average chunk upload time
                        avg_chunk_time = sum(chunk_times) / len(chunk_times) if chunk_times else 0
                        fastest_chunk = min(chunk_times) if chunk_times else 0
                        slowest_chunk = max(chunk_times) if chunk_times else 0
                        
                        # Estimate time remaining
                        if file_size > 0 and avg_speed_mbps > 0:
                            remaining_mb = (file_size - total_size) / (1024*1024)
                            eta_seconds = remaining_mb / avg_speed_mbps
                            eta_minutes = eta_seconds / 60
                            eta_str = f"{eta_minutes:.1f}min" if eta_minutes > 1 else f"{eta_seconds:.0f}s"
                        else:
                            eta_str = "unknown"
                        
                        # 📊 LOG: Detailed progress report
                        logger.info(f"📈 UPLOAD PROGRESS: Part {part_number}/{estimated_parts}, {progress_percent:.1f}% complete, {avg_speed_mbps:.1f}MB/s avg")
                        logger.info(f"⏱️  TIMING STATS: AvgChunk={avg_chunk_time:.1f}s, Fastest={fastest_chunk:.1f}s, Slowest={slowest_chunk:.1f}s, ETA={eta_str}")
                        
                        last_progress_time = current_time
                    
                    part_number += 1
                    
                except Exception as e:
                    logger.error(f"❌ CHUNK {part_number} UPLOAD FAILED: {str(e)}")
                    await self.cleanup_failed_upload(s3_key, upload_id)
                    return None

            # Complete multipart upload with final summary
            total_chunks = len(parts)
            logger.info(f"🔄 COMPLETING MULTIPART UPLOAD: {total_chunks} chunks uploaded, finalizing...")
            completion_start = time.time()
            
            await loop.run_in_executor(
                self.executor,
                lambda: self.s3_client.complete_multipart_upload(
                    Bucket=self.bucket_name,
                    Key=s3_key,
                    UploadId=upload_id,
                    MultipartUpload={'Parts': parts}
                )
            )
            
            completion_time = time.time() - completion_start
            total_time = time.time() - start_time
            avg_speed_mbps = (total_size / (1024*1024)) / total_time if total_time > 0 else 0
            
            # Calculate final chunk statistics
            avg_chunk_time = sum(chunk_times) / len(chunk_times) if chunk_times else 0
            total_upload_time = sum(chunk_times)
            overhead_time = total_time - total_upload_time
            
            # 📊 LOG: Final upload summary
            logger.info(f"🎉 MULTIPART UPLOAD COMPLETED: {s3_key.split('/')[-1]}")
            logger.info(f"📊 FINAL STATS: {total_size / (1024*1024*1024):.2f}GB, {total_chunks} chunks, {avg_speed_mbps:.1f}MB/s avg")
            logger.info(f"⏱️  TIME BREAKDOWN: TotalTime={total_time:.1f}s, UploadTime={total_upload_time:.1f}s, Overhead={overhead_time:.1f}s, Completion={completion_time:.1f}s")
            logger.info(f"🔧 CHUNK PERFORMANCE: AvgSize={optimal_chunk_size / (1024*1024):.0f}MB, AvgTime={avg_chunk_time:.1f}s per chunk")
            
            return {
                "original_filename": file.filename,
                "content_type": content_type,
                "size": total_size,
                "s3_key": s3_key,
                "s3_url": self.get_public_url(s3_key, content_type),
                "parts_count": len(parts),
                "chunk_size_mb": optimal_chunk_size / (1024*1024),
                # Additional tracking info
                "total_upload_time_seconds": round(total_upload_time, 2),
                "overhead_time_seconds": round(overhead_time, 2),
                "average_chunk_time_seconds": round(avg_chunk_time, 2),
                "completion_time_seconds": round(completion_time, 2)
            }
            
        except Exception as e:
            logger.error(f"❌ LARGE VIDEO UPLOAD FAILED: {str(e)}")
            if upload_id:
                await self.cleanup_failed_upload(s3_key, upload_id)
            return None
    # ============ ENHANCED URL GENERATION FOR LARGE VIDEOS ============
    
    def get_public_url(self, s3_key: str, content_type: str = None) -> str:
        """Enhanced URL generation with better video streaming support."""
        base_url = f"https://{self.bucket_name}.s3.{settings.aws_region}.amazonaws.com/{s3_key}"
        
        # For video files, especially large ones, use presigned URL for better streaming
        if content_type and content_type.startswith('video/'):
            # Use longer expiry for large videos (7 days)
            presigned_url = self.generate_presigned_url(s3_key, expires_in=604800, content_type=content_type)
            return presigned_url or base_url
        
        # For images, use direct URL
        return base_url
    
# Create global instance
s3_manager = S3Manager()