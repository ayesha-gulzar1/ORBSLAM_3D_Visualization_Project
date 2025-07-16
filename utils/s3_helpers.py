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

    def get_public_url(self, s3_key: str) -> str:
        """Generate a direct public URL for file access (no expiration)."""
        return f"https://{self.bucket_name}.s3.{settings.aws_region}.amazonaws.com/{s3_key}"

    def generate_presigned_url(self, s3_key: str, expires_in: int = 86400) -> Optional[str]:
        """Generate a presigned URL for file download (fallback for private files)."""
        try:
            url = self.s3_client.generate_presigned_url(
                'get_object',
                Params={
                    'Bucket': self.bucket_name,
                    'Key': s3_key
                },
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

    async def delete_capture_directory(self, project_id: int, capture_id: int) -> bool:
        """Delete capture directory - efficient version with known project_id."""
        try:
            prefix = f"{settings.s3_prefix}{project_id}/captures/{capture_id}/"
            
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
                logger.info(f"Deleted capture directory {project_id}/{capture_id} with {len(objects_to_delete)} objects")
                return success
                
            logger.info(f"No objects found for capture directory {project_id}/{capture_id}")
            return True
            
        except Exception as e:
            logger.error(f"Failed to delete capture directory {project_id}/{capture_id}: {str(e)}")
            raise

    async def delete_file_by_s3_key(self, s3_key: str) -> bool:
        """Delete a specific file by its S3 key."""
        return await self.delete_single_object(s3_key)

    # ============ UTILITY METHODS ============
    
    async def get_object_metadata(self, s3_key: str) -> Optional[Dict]:
        """Get metadata for an S3 object."""
        try:
            loop = asyncio.get_event_loop()
            response = await loop.run_in_executor(
                self.executor,
                lambda: self.s3_client.head_object(
                    Bucket=self.bucket_name,
                    Key=s3_key
                )
            )
            
            return {
                'size': response.get('ContentLength', 0),
                'content_type': response.get('ContentType'),
                'last_modified': response.get('LastModified'),
                'etag': response.get('ETag', '').strip('"')
            }
            
        except ClientError as e:
            if e.response['Error']['Code'] == '404':
                return None
            else:
                logger.error(f"Error getting object metadata {s3_key}: {e}")
                raise
        except Exception as e:
            logger.error(f"Unexpected error getting metadata {s3_key}: {e}")
            raise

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
                'ContentDisposition': 'inline',
                'CacheControl': 'max-age=86400'
            }
            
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
            content_type = "application/octet-stream"  # Set generic content type for .insp
        elif file_extension in settings.insta360_video_extensions:
            subfolder = "videos" 
            content_type = "application/octet-stream"  # Set generic content type for .insv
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

    async def upload_file(self, file: UploadFile, project_id: int, file_type: str) -> Optional[dict]:
        """Upload a file to the appropriate project directory in S3 (legacy method)."""
        if not file.filename:
            return None

        # Determine file type and subfolder - ONLY INSTA360 FILES ALLOWED
        file_extension = os.path.splitext(file.filename)[1].lower()
        
        # Check if it's an Insta360 file by extension - ONLY THESE ARE ALLOWED
        if file_extension in settings.insta360_photo_extensions:
            subfolder = "pictures"
            content_type = "application/octet-stream"  # Set generic content type for .insp
        elif file_extension in settings.insta360_video_extensions:
            subfolder = "videos" 
            content_type = "application/octet-stream"  # Set generic content type for .insv
        else:
            raise ValueError(f"Only Insta360 files are allowed. Unsupported file extension: {file_extension}. Only .insp and .insv files are accepted.")

        # Generate S3 key with original filename + timestamp
        timestamp = int(time.time())
        original_name = os.path.splitext(file.filename)[0]
        file_extension = os.path.splitext(file.filename)[1]
        # Clean filename: remove special characters, keep only alphanumeric, dots, hyphens, underscores
        safe_filename = re.sub(r'[^a-zA-Z0-9._-]', '_', original_name)
        s3_key = f"{settings.s3_prefix}{project_id}/{subfolder}/{safe_filename}_{timestamp}{file_extension}"

        try:
            # Start timing the upload process
            upload_start_time = time.time()
            
            logger.info(f"Starting upload: {file.filename}")

            # Time the actual S3 upload
            s3_upload_start = time.time()
            
            # Use smart streaming upload
            upload_result = await self.upload_file_streaming_smart(file, s3_key, content_type)
            
            s3_upload_time = time.time() - s3_upload_start
            
            if not upload_result:
                return None

            actual_file_size = upload_result["size"]

            # Final validation of file size
            if actual_file_size > settings.max_file_size:
                raise ValueError(f"File size exceeds maximum allowed size of {settings.max_file_size} bytes")

            # Generate public URL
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

# Create global instance
s3_manager = S3Manager()