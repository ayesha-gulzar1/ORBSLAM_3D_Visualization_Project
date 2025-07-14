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
        self.multipart_threshold = 100 * 1024 * 1024  # 100MB
        self.multipart_chunksize = 10 * 1024 * 1024   # 10MB chunks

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
            print(f"Error generating presigned URL: {e}")
            return None

    async def upload_file_object_multipart(self, file_data: bytes, s3_key: str, content_type: str = None) -> bool:
        """Upload large files using multipart upload for better performance and reliability."""
        try:
            # Default content type if not provided
            if not content_type:
                content_type = mimetypes.guess_type(s3_key)[0] or 'application/octet-stream'
            
            file_size = len(file_data)
            print(f"Starting multipart upload for {s3_key} ({file_size / (1024*1024):.2f}MB)")
            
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
            print(f"Multipart upload initiated: {upload_id}")
            
            # Calculate number of parts
            part_size = self.multipart_chunksize
            total_parts = math.ceil(file_size / part_size)
            
            # Upload parts concurrently
            parts = []
            upload_tasks = []
            
            for part_number in range(1, total_parts + 1):
                start = (part_number - 1) * part_size
                end = min(start + part_size, file_size)
                part_data = file_data[start:end]
                
                task = self._upload_part(
                    part_data, s3_key, upload_id, part_number
                )
                upload_tasks.append(task)
            
            # Wait for all parts to complete
            part_results = await asyncio.gather(*upload_tasks, return_exceptions=True)
            
            # Check for errors and collect part info
            for i, result in enumerate(part_results):
                if isinstance(result, Exception):
                    print(f"Error uploading part {i+1}: {result}")
                    # Abort multipart upload on error
                    await loop.run_in_executor(
                        self.executor,
                        lambda: self.s3_client.abort_multipart_upload(
                            Bucket=self.bucket_name,
                            Key=s3_key,
                            UploadId=upload_id
                        )
                    )
                    return False
                else:
                    parts.append(result)
            
            # Sort parts by part number
            parts.sort(key=lambda x: x['PartNumber'])
            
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
            
            print(f"Multipart upload completed successfully: {s3_key}")
            return True
            
        except Exception as e:
            print(f"Error in multipart upload: {e}")
            # Try to abort the upload if it was started
            if 'upload_id' in locals():
                try:
                    await loop.run_in_executor(
                        self.executor,
                        lambda: self.s3_client.abort_multipart_upload(
                            Bucket=self.bucket_name,
                            Key=s3_key,
                            UploadId=upload_id
                        )
                    )
                except:
                    pass
            return False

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

    async def upload_file_streaming(self, file: UploadFile, s3_key: str, content_type: str = None) -> tuple[bool, int]:
        """Upload file using streaming to avoid loading entire file into memory."""
        try:
            if not content_type:
                content_type = mimetypes.guess_type(s3_key)[0] or 'application/octet-stream'
            
            # Read file in chunks to reduce memory usage
            chunk_size = 8192  # 8KB chunks
            file_data = b''
            
            while True:
                chunk = await file.read(chunk_size)
                if not chunk:
                    break
                file_data += chunk
            
            # Reset file position for potential re-use
            await file.seek(0)
            
            file_size = len(file_data)
            success = await self.upload_file_object(file_data, s3_key, content_type)
            return success, file_size
            
        except Exception as e:
            print(f"Error in streaming upload: {e}")
            return False, 0

    async def upload_file_object(self, file_data: bytes, s3_key: str, content_type: str = None) -> bool:
        """Upload a bytes object to S3 with automatic multipart for large files."""
        try:
            # Default content type if not provided
            if not content_type:
                content_type = mimetypes.guess_type(s3_key)[0] or 'application/octet-stream'
            
            file_size = len(file_data)
            
            # Use multipart upload for large files
            if file_size > self.multipart_threshold:
                print(f"File size {file_size / (1024*1024):.2f}MB exceeds threshold, using multipart upload")
                return await self.upload_file_object_multipart(file_data, s3_key, content_type)
            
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
            print(f"Standard upload completed: {s3_key} ({file_size / (1024*1024):.2f}MB)")
            return True
            
        except Exception as e:
            print(f"Error uploading file to S3: {e}")
            return False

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
                print(f"Warning: Could not create directory marker {directory}: {e}")
        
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
                print(f"Warning: Could not create capture directory marker {directory}: {e}")
        
        return capture_path

    async def upload_file_to_capture(self, file: UploadFile, project_id: int, capture_id: int, file_type: str) -> Optional[dict]:
        """Upload a file to a specific capture in S3 with improved multipart support."""
        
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
            
            # Check file size first to validate against max_file_size
            file_size = 0
            if hasattr(file, 'size') and file.size:
                file_size = file.size
            else:
                # Estimate size by seeking to end
                current_pos = file.file.tell() if hasattr(file.file, 'tell') else 0
                try:
                    await file.seek(0, 2)  # Seek to end
                    file_size = file.file.tell() if hasattr(file.file, 'tell') else 0
                    await file.seek(current_pos)  # Reset to original position
                except:
                    # If seek fails, we'll get size during read
                    pass
            
            if file_size > 0 and file_size > settings.max_file_size:
                raise ValueError(f"File size exceeds maximum allowed size of {settings.max_file_size} bytes")

            print(f"Uploading {file.filename} (estimated {file_size / (1024*1024):.2f}MB)")
            
            # Time the actual S3 upload
            s3_upload_start = time.time()
            
            # Use streaming upload for better memory efficiency
            success, actual_file_size = await self.upload_file_streaming(file, s3_key, content_type)
            
            s3_upload_time = time.time() - s3_upload_start
            
            if not success:
                return None

            # Final validation of file size
            if actual_file_size > settings.max_file_size:
                raise ValueError(f"File size exceeds maximum allowed size of {settings.max_file_size} bytes")

            # Generate public URL (clean and short)
            public_url = self.get_public_url(s3_key)
            
            # Calculate total upload time
            total_upload_time = time.time() - upload_start_time
            
            # Log upload performance
            file_size_mb = actual_file_size / (1024 * 1024)
            upload_speed_mbps = file_size_mb / s3_upload_time if s3_upload_time > 0 else 0
            upload_method = "multipart" if actual_file_size > self.multipart_threshold else "standard"
            
            print(f"Upload completed: {file.filename} ({file_size_mb:.2f}MB) in {total_upload_time:.2f}s (S3: {s3_upload_time:.2f}s, {upload_speed_mbps:.2f}MB/s) [{upload_method}]")
            print(f"Public URL: {public_url}")
            
            return {
                "original_filename": file.filename,
                "content_type": content_type,
                "size": actual_file_size,
                "s3_key": s3_key,
                "s3_url": public_url,  # Use public URL instead of presigned
                "upload_time_seconds": round(total_upload_time, 2),
                "s3_upload_time_seconds": round(s3_upload_time, 2),
                "upload_speed_mbps": round(upload_speed_mbps, 2),
                "upload_method": upload_method
            }

        except Exception as e:
            print(f"Error uploading file: {e}")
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
            
            # Check file size first
            file_size = 0
            if hasattr(file, 'size') and file.size:
                file_size = file.size
            else:
                # Estimate size by seeking to end
                current_pos = file.file.tell() if hasattr(file.file, 'tell') else 0
                try:
                    await file.seek(0, 2)  # Seek to end
                    file_size = file.file.tell() if hasattr(file.file, 'tell') else 0
                    await file.seek(current_pos)  # Reset to original position
                except:
                    # If seek fails, we'll get size during read
                    pass
            
            if file_size > 0 and file_size > settings.max_file_size:
                raise ValueError(f"File size exceeds maximum allowed size of {settings.max_file_size} bytes")

            print(f"Uploading {file.filename} (estimated {file_size / (1024*1024):.2f}MB)")

            # Time the actual S3 upload
            s3_upload_start = time.time()
            
            # Use streaming upload for better memory efficiency
            success, actual_file_size = await self.upload_file_streaming(file, s3_key, content_type)
            
            s3_upload_time = time.time() - s3_upload_start
            
            if not success:
                return None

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
            upload_method = "multipart" if actual_file_size > self.multipart_threshold else "standard"
            
            print(f"Upload completed: {file.filename} ({file_size_mb:.2f}MB) in {total_upload_time:.2f}s (S3: {s3_upload_time:.2f}s, {upload_speed_mbps:.2f}MB/s) [{upload_method}]")
            print(f"Public URL: {public_url}")
            
            return {
                "original_filename": file.filename,
                "content_type": content_type,
                "size": actual_file_size,
                "s3_key": s3_key,
                "s3_url": public_url,
                "upload_time_seconds": round(total_upload_time, 2),
                "s3_upload_time_seconds": round(s3_upload_time, 2),
                "upload_speed_mbps": round(upload_speed_mbps, 2),
                "upload_method": upload_method
            }

        except Exception as e:
            print(f"Error uploading file: {e}")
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
            print(f"Error listing directories: {e}")
            raise e

# Create global instance
s3_manager = S3Manager()