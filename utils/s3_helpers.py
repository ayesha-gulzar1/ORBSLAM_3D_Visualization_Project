import boto3
from botocore.exceptions import ClientError
from settings import settings
from typing import Optional, BinaryIO, List, Dict, Tuple, Any
import asyncio
from concurrent.futures import ThreadPoolExecutor
import os
import re
import time
from fastapi import UploadFile
import mimetypes
import math
import logging
from dataclasses import dataclass
from enum import Enum

logger = logging.getLogger(__name__)

class UploadMethod(Enum):
    STANDARD = "standard"
    MULTIPART_SEQUENTIAL = "multipart_sequential"
    MULTIPART_CONCURRENT = "multipart_concurrent"

class EnhancedS3Manager:
    def __init__(self):
        # 🚀 OPTIMIZED: Enhanced S3 client configuration for better performance
        self.s3_client = boto3.client(
            's3',
            aws_access_key_id=settings.aws_access_key_id,
            aws_secret_access_key=settings.aws_secret_access_key,
            region_name=settings.aws_region,
            config=boto3.session.Config(
                # Optimize for large file uploads
                max_pool_connections=50,
                retries={'max_attempts': 3, 'mode': 'adaptive'},
                # Enable TCP keepalive
                tcp_keepalive=True,
                # Optimize timeouts for large files
                connect_timeout=120,  # Increased from 60
                read_timeout=1800,  # 30 minutes for large chunks (increased from 15)
            )
        )
        self.bucket_name = settings.s3_bucket_name
        
        # 🚀 OPTIMIZED: Increased thread pool for better concurrency
        self.executor = ThreadPoolExecutor(max_workers=min(20, settings.max_upload_workers * 3))
        
        # 🚀 ENHANCED: Optimized multipart upload configuration
        self.multipart_threshold = 50 * 1024 * 1024   # 50MB threshold (lower for faster start)
        self.max_concurrent_parts = min(10, os.cpu_count() * 2)  # Scale with CPU cores
        self.max_retries = 5  # Increased retry attempts
        self.retry_delay_base = 1.5  # Faster retry progression
        
        # 🚀 NEW: Performance monitoring
        self.upload_stats = {
            'total_uploads': 0,
            'successful_uploads': 0,
            'failed_uploads': 0,
            'average_speed_mbps': 0
        }

    def calculate_optimal_chunk_size(self, file_size: int, recent_speed_mbps: float = 0) -> int:
        """🚀 OPTIMIZED: Calculate optimal chunk size based on file size, network speed, and system resources."""
        # 🚀 NEW: Consider system memory and CPU cores
        cpu_cores = os.cpu_count() or 4
        
        # Base chunk sizes optimized for performance
        if recent_speed_mbps > 0:
            if recent_speed_mbps < 10:  # Slow connection
                base_chunk = 32 * 1024 * 1024  # 32MB (increased from 16MB)
            elif recent_speed_mbps < 50:  # Medium connection
                base_chunk = 64 * 1024 * 1024  # 64MB (increased from 32MB)
            else:  # Fast connection
                base_chunk = 256 * 1024 * 1024  # 256MB (increased from 128MB)
        else:
            # 🚀 OPTIMIZED: Aggressive sizing for large files
            if file_size > 5 * 1024 * 1024 * 1024:  # > 5GB
                base_chunk = 200 * 1024 * 1024  # 200MB for very large files
            elif file_size > 2 * 1024 * 1024 * 1024:  # > 2GB
                base_chunk = 150 * 1024 * 1024  # 150MB for large files
            elif file_size > 500 * 1024 * 1024:  # > 500MB
                base_chunk = 100 * 1024 * 1024  # 100MB for medium files
            else:
                base_chunk = 64 * 1024 * 1024   # 64MB for smaller files
        
        # 🚀 NEW: Scale with CPU cores for better parallelization
        if cpu_cores >= 8:
            base_chunk = min(base_chunk * 1.5, 300 * 1024 * 1024)  # Up to 300MB on powerful systems
        elif cpu_cores >= 4:
            base_chunk = min(base_chunk * 1.2, 200 * 1024 * 1024)  # Up to 200MB on mid-range systems
        
        # Ensure chunk size is within S3 limits (5MB - 5GB)
        min_chunk = 5 * 1024 * 1024   # 5MB minimum
        max_chunk = 500 * 1024 * 1024  # 500MB maximum (reduced from 5GB for better performance)
        
        optimal_size = max(min_chunk, min(int(base_chunk), max_chunk))
        
        logger.info(f"🎯 OPTIMAL CHUNK SIZE: {optimal_size/(1024*1024):.0f}MB (file: {file_size/(1024**3):.1f}GB, cores: {cpu_cores})")
        return optimal_size

    async def upload_part_with_retry(
        self, 
        chunk_data: bytes, 
        s3_key: str, 
        upload_id: str, 
        part_number: int,
        semaphore: asyncio.Semaphore
    ) -> Dict:
        """Upload a single part with retry logic."""
        async with semaphore:  # Limit concurrent uploads
            for attempt in range(self.max_retries):
                try:
                    start_time = time.time()
                    
                    # Upload the part
                    loop = asyncio.get_event_loop()
                    response = await loop.run_in_executor(
                        self.executor,
                        lambda: self.s3_client.upload_part(
                            Bucket=self.bucket_name,
                            Key=s3_key,
                            PartNumber=part_number,
                            UploadId=upload_id,
                            Body=chunk_data
                        )
                    )
                    
                    # Log successful upload
                    upload_time = time.time() - start_time
                    chunk_size_mb = len(chunk_data) / (1024*1024)
                    speed_mbps = chunk_size_mb / upload_time if upload_time > 0 else 0
                    
                    if part_number % 5 == 0 or attempt > 0:  # Log every 5th part or retries
                        logger.info(f"✅ Part {part_number}: {chunk_size_mb:.1f}MB in {upload_time:.1f}s ({speed_mbps:.1f}MB/s) [attempt {attempt + 1}]")
                    
                    return {
                        'ETag': response['ETag'],
                        'PartNumber': part_number,
                        'Size': len(chunk_data),
                        'UploadTime': upload_time
                    }
                    
                except Exception as e:
                    if attempt == self.max_retries - 1:
                        logger.error(f"❌ Part {part_number} failed after {self.max_retries} attempts: {str(e)}")
                        raise
                    else:
                        delay = self.retry_delay_base ** attempt
                        logger.warning(f"⚠️ Part {part_number} failed (attempt {attempt + 1}), retrying in {delay}s: {str(e)}")
                        await asyncio.sleep(delay)

    async def read_file_in_chunks(self, file: UploadFile, chunk_size: int) -> List[bytes]:
        """Read file in chunks for concurrent upload."""
        chunks = []
        await file.seek(0)
        
        while True:
            chunk_data = await file.read(chunk_size)
            if not chunk_data:
                break
            chunks.append(chunk_data)
            
        logger.info(f"📋 File read into {len(chunks)} chunks of {chunk_size/(1024*1024):.1f}MB each")
        return chunks

    async def upload_file_concurrent_multipart(
        self, 
        file: UploadFile, 
        s3_key: str, 
        content_type: str = None,
        file_size: int = None
    ) -> Optional[Dict]:
        """🚀 NEW: Concurrent multipart upload."""
        upload_id = None
        
        try:
            if not content_type:
                content_type = mimetypes.guess_type(s3_key)[0] or 'application/octet-stream'
            
            # Calculate optimal chunk size
            chunk_size = self.calculate_optimal_chunk_size(file_size or 0)
            logger.info(f"🔧 CONCURRENT UPLOAD: Using {chunk_size/(1024*1024):.0f}MB chunks with max {self.max_concurrent_parts} concurrent")
            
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
            logger.info(f"📤 Multipart upload initialized: {upload_id[:8]}...")
            
            # Create semaphore for concurrent uploads
            semaphore = asyncio.Semaphore(self.max_concurrent_parts)
            
            # Stream and upload chunks concurrently
            part_number = 1
            upload_tasks = []
            total_size = 0
            
            await file.seek(0)
            
            # Read and create upload tasks
            while True:
                chunk_data = await file.read(chunk_size)
                if not chunk_data:
                    break
                    
                total_size += len(chunk_data)
                
                # Create upload task
                task = self.upload_part_with_retry(
                    chunk_data, s3_key, upload_id, part_number, semaphore
                )
                upload_tasks.append(task)
                part_number += 1
            
            logger.info(f"📦 Uploading {len(upload_tasks)} parts concurrently...")
            
            # Execute all uploads concurrently
            start_time = time.time()
            parts_results = await asyncio.gather(*upload_tasks)
            upload_time = time.time() - start_time
            
            # Sort parts by part number (important for S3)
            parts_for_completion = sorted([
                {'ETag': part['ETag'], 'PartNumber': part['PartNumber']} 
                for part in parts_results
            ], key=lambda x: x['PartNumber'])
            
            # Calculate average speed
            average_speed_mbps = (total_size / (1024*1024)) / upload_time if upload_time > 0 else 0
            
            logger.info(f"✅ All parts uploaded in {upload_time:.1f}s (avg: {average_speed_mbps:.1f}MB/s)")
            
            # Complete multipart upload
            completion_start = time.time()
            await asyncio.wait_for(
                loop.run_in_executor(
                    self.executor,
                    lambda: self.s3_client.complete_multipart_upload(
                        Bucket=self.bucket_name,
                        Key=s3_key,
                        UploadId=upload_id,
                        MultipartUpload={'Parts': parts_for_completion}
                    )
                ),
                timeout=300  # 5 minute timeout
            )
            
            completion_time = time.time() - completion_start
            total_time = upload_time + completion_time
            
            # Calculate statistics
            total_size_actual = sum(part['Size'] for part in parts_results)
            average_part_time = sum(part['UploadTime'] for part in parts_results) / len(parts_results)
            
            logger.info(f"🎉 CONCURRENT UPLOAD COMPLETE:")
            logger.info(f"   Size: {total_size_actual/(1024**3):.2f}GB")
            logger.info(f"   Parts: {len(parts_results)} concurrent")
            logger.info(f"   Upload time: {upload_time:.1f}s")
            logger.info(f"   Completion time: {completion_time:.1f}s") 
            logger.info(f"   Total time: {total_time:.1f}s")
            logger.info(f"   Average speed: {average_speed_mbps:.1f}MB/s")
            logger.info(f"   Time savings: ~{(average_part_time * len(parts_results) - upload_time):.1f}s vs sequential")
            
            return {
                "original_filename": file.filename,
                "content_type": content_type,
                "size": total_size_actual,
                "s3_key": s3_key,
                "s3_url": self.get_public_url(s3_key, content_type),
                "parts_count": len(parts_results),
                "upload_time_seconds": upload_time,
                "completion_time_seconds": completion_time,
                "total_time_seconds": total_time,
                "average_speed_mbps": round(average_speed_mbps, 2),
                "upload_method": UploadMethod.MULTIPART_CONCURRENT.value,
                "concurrent_parts": self.max_concurrent_parts,
                "chunk_size_mb": chunk_size / (1024*1024)
            }
            
        except asyncio.TimeoutError:
            logger.error("⏰ CONCURRENT UPLOAD TIMEOUT")
            if upload_id:
                await self.cleanup_failed_upload(s3_key, upload_id)
            return None
        except Exception as e:
            logger.error(f"❌ CONCURRENT UPLOAD FAILED: {str(e)}")
            if upload_id:
                await self.cleanup_failed_upload(s3_key, upload_id)
            return None

    # 🚀 NEW: This is the missing method that was causing the error
    async def upload_large_video_streaming_multipart(
        self, 
        file_wrapper, 
        s3_key: str, 
        content_type: str, 
        file_size: int
    ) -> Optional[Dict]:
        """Upload large video using streaming multipart upload."""
        upload_id = None
        
        try:
            logger.info(f"🚀 STREAMING MULTIPART: Starting upload of {file_size/(1024**3):.2f}GB video")
            
            # Calculate optimal chunk size for large files
            chunk_size = self.calculate_optimal_chunk_size(file_size)
            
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
            
            # Stream and upload parts
            part_number = 1
            parts = []
            total_uploaded = 0
            
            while True:
                chunk_data = await file_wrapper.read(chunk_size)
                if not chunk_data:
                    break
                    
                chunk_size_actual = len(chunk_data)
                total_uploaded += chunk_size_actual
                
                # Upload part with retry
                semaphore = asyncio.Semaphore(1)  # Sequential for streaming
                part_result = await self.upload_part_with_retry(
                    chunk_data, s3_key, upload_id, part_number, semaphore
                )
                
                parts.append({
                    'ETag': part_result['ETag'],
                    'PartNumber': part_result['PartNumber']
                })
                
                part_number += 1
                
                # Progress logging
                if part_number % 5 == 0:
                    progress_pct = (total_uploaded / file_size) * 100
                    logger.info(f"📤 STREAMING PROGRESS: {progress_pct:.1f}% ({total_uploaded/(1024**3):.2f}GB)")

            # Complete multipart upload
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
                timeout=300
            )
            
            logger.info(f"✅ STREAMING MULTIPART COMPLETE: {total_uploaded/(1024**3):.2f}GB")
            
            return {
                "s3_url": self.get_public_url(s3_key, content_type),
                "size": total_uploaded,
                "upload_method": "streaming_multipart"
            }
            
        except Exception as e:
            logger.error(f"❌ STREAMING MULTIPART FAILED: {str(e)}")
            if upload_id:
                await self.cleanup_failed_upload(s3_key, upload_id)
            return None

    async def upload_file_streaming_smart_enhanced(
        self, 
        file: UploadFile, 
        s3_key: str, 
        content_type: str = None,
        progress_callback = None  # 🚀 NEW: Added progress callback
    ) -> Optional[Dict]:
        """🔧 ENHANCED: Smart upload with concurrent multipart option and progress tracking."""
        try:
            if not content_type:
                content_type = mimetypes.guess_type(s3_key)[0] or 'application/octet-stream'
            
            # Get file size more reliably
            if progress_callback:
                progress_callback(25, "Calculating file size...")
                
            file_size = await self.get_upload_file_size(file)
            file_size_gb = file_size / (1024**3) if file_size > 0 else 0
            
            # Early size validation
            if file_size > 0 and file_size > settings.max_file_size:
                if progress_callback:
                    progress_callback(0, f"File size ({file_size_gb:.2f}GB) exceeds maximum allowed")
                raise ValueError(f"File size ({file_size_gb:.2f}GB) exceeds maximum allowed size")

            # 🚀 OPTIMIZED: Enhanced upload method selection
            if file_size > 0 and file_size > self.multipart_threshold:
                # For ultra-large files (>5GB), use memory-optimized streaming
                if file_size > 5 * 1024 * 1024 * 1024:  # > 5GB
                    logger.info(f"🚀 Using ULTRA STREAMING for {file_size_gb:.2f}GB file")
                    if progress_callback:
                        progress_callback(30, f"Using ultra-streaming for {file_size_gb:.2f}GB file...")
                    return await self.upload_ultra_large_file_streaming(
                        file, s3_key, content_type, file_size, progress_callback
                    )
                # For large files (>500MB), use concurrent multipart for better performance
                elif file_size > 500 * 1024 * 1024:  # > 500MB
                    logger.info(f"🚀 Using CONCURRENT multipart for {file_size_gb:.2f}GB file")
                    if progress_callback:
                        progress_callback(30, f"Using concurrent multipart for {file_size_gb:.2f}GB file...")
                    return await self.upload_file_concurrent_multipart_with_progress(
                        file, s3_key, content_type, file_size, progress_callback
                    )
                else:
                    logger.info(f"📤 Using SEQUENTIAL multipart for {file_size_gb:.2f}GB file")
                    if progress_callback:
                        progress_callback(30, f"Using sequential multipart for {file_size_gb:.2f}GB file...")
                    return await self.upload_file_streaming_multipart_enhanced_with_progress(
                        file, s3_key, content_type, file_size, progress_callback
                    )
            else:
                logger.info(f"📁 Using STANDARD upload for {file_size_gb:.2f}GB file")
                if progress_callback:
                    progress_callback(30, f"Using standard upload for {file_size_gb:.2f}GB file...")
                
                # For smaller files, use standard upload
                await file.seek(0)
                file_data = await file.read()
                
                if progress_callback:
                    progress_callback(50, "Starting standard upload...")
                
                # Final size check after reading
                actual_size = len(file_data)
                if actual_size > settings.max_file_size:
                    if progress_callback:
                        progress_callback(0, f"File size ({actual_size / (1024**3):.2f}GB) exceeds maximum")
                    raise ValueError(f"File size ({actual_size / (1024**3):.2f}GB) exceeds maximum allowed size")
                
                if progress_callback:
                    progress_callback(70, "Uploading to S3...")
                    
                success = await self.upload_file_object(file_data, s3_key, content_type)
                
                if success:
                    if progress_callback:
                        progress_callback(100, "Standard upload completed successfully!")
                    return {
                        "original_filename": file.filename,
                        "content_type": content_type,
                        "size": actual_size,
                        "s3_key": s3_key,
                        "s3_url": self.get_public_url(s3_key, content_type),
                        "upload_method": UploadMethod.STANDARD.value
                    }
                else:
                    if progress_callback:
                        progress_callback(0, "Standard upload failed")
                    return None
                        
        except Exception as e:
            logger.error(f"❌ Enhanced smart upload failed: {e}")
            if progress_callback:
                progress_callback(0, f"Upload failed: {str(e)}")
            return None

    async def upload_file_streaming_multipart_enhanced_with_progress(
        self, 
        file: UploadFile, 
        s3_key: str, 
        content_type: str = None,
        file_size: int = None,
        progress_callback = None  # 🚀 NEW: Added progress callback
    ) -> Optional[Dict]:
        """🔧 ENHANCED: Sequential multipart with better retry and progress tracking."""
        upload_id = None
        
        try:
            if not content_type:
                content_type = mimetypes.guess_type(s3_key)[0] or 'application/octet-stream'
            
            # Calculate optimal chunk size
            chunk_size = self.calculate_optimal_chunk_size(file_size or 0)
            
            if progress_callback:
                progress_callback(35, f"Initializing sequential multipart upload with {chunk_size/(1024*1024):.0f}MB chunks...")
            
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
            
            if progress_callback:
                progress_callback(40, "Starting sequential part uploads...")
            
            # Upload parts sequentially with retry
            part_number = 1
            parts = []
            total_size = 0
            await file.seek(0)
            start_time = time.time()
            
            while True:
                chunk_data = await file.read(chunk_size)
                if not chunk_data:
                    break
                    
                chunk_size_actual = len(chunk_data)
                total_size += chunk_size_actual
                
                # Calculate progress (40% to 85% reserved for upload)
                if file_size and file_size > 0:
                    upload_progress = (total_size / file_size) * 45  # 45% range
                    total_progress = 40 + upload_progress
                    if progress_callback:
                        progress_callback(min(85, total_progress), f"Uploading part {part_number}...")
                
                # Upload part with retry
                semaphore = asyncio.Semaphore(1)  # Sequential
                part_result = await self.upload_part_with_retry(
                    chunk_data, s3_key, upload_id, part_number, semaphore
                )
                
                parts.append({
                    'ETag': part_result['ETag'],
                    'PartNumber': part_result['PartNumber']
                })
                
                part_number += 1

            if progress_callback:
                progress_callback(90, "Completing multipart upload...")

            # Complete multipart upload
            completion_start = time.time()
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
                timeout=300
            )

            completion_time = time.time() - completion_start
            total_time = time.time() - start_time + completion_time
            
            # Calculate average speed
            average_speed_mbps = (total_size / (1024*1024)) / total_time if total_time > 0 else 0

            logger.info(f"✅ SEQUENTIAL MULTIPART COMPLETE: {total_size/(1024**3):.2f}GB in {total_time:.1f}s ({average_speed_mbps:.1f}MB/s)")
            
            if progress_callback:
                progress_callback(100, "Sequential multipart upload completed successfully!")
            
            return {
                "original_filename": file.filename,
                "content_type": content_type,
                "size": total_size,
                "s3_key": s3_key,
                "s3_url": self.get_public_url(s3_key, content_type),
                "parts_count": len(parts),
                "upload_time_seconds": total_time,
                "average_speed_mbps": round(average_speed_mbps, 2),
                "upload_method": UploadMethod.MULTIPART_SEQUENTIAL.value,
                "chunk_size_mb": chunk_size / (1024*1024)
            }
            
        except Exception as e:
            logger.error(f"❌ ENHANCED MULTIPART WITH PROGRESS FAILED: {str(e)}")
            if progress_callback:
                progress_callback(0, f"Sequential multipart upload failed: {str(e)}")
            if upload_id:
                await self.cleanup_failed_upload(s3_key, upload_id)
            return None

    async def upload_file_streaming_multipart_enhanced(
        self, 
        file: UploadFile, 
        s3_key: str, 
        content_type: str = None,
        file_size: int = None
    ) -> Optional[Dict]:
        """🔧 ENHANCED: Sequential multipart with better retry."""
        upload_id = None
        
        try:
            if not content_type:
                content_type = mimetypes.guess_type(s3_key)[0] or 'application/octet-stream'
            
            # Calculate optimal chunk size
            chunk_size = self.calculate_optimal_chunk_size(file_size or 0)
            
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
            
            # Upload parts sequentially with retry
            part_number = 1
            parts = []
            total_size = 0
            await file.seek(0)
            start_time = time.time()
            
            while True:
                chunk_data = await file.read(chunk_size)
                if not chunk_data:
                    break
                    
                chunk_size_actual = len(chunk_data)
                total_size += chunk_size_actual
                
                # Upload part with retry
                semaphore = asyncio.Semaphore(1)  # Sequential
                part_result = await self.upload_part_with_retry(
                    chunk_data, s3_key, upload_id, part_number, semaphore
                )
                
                parts.append({
                    'ETag': part_result['ETag'],
                    'PartNumber': part_result['PartNumber']
                })
                
                part_number += 1

            # Complete multipart upload
            completion_start = time.time()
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
                timeout=300
            )

            completion_time = time.time() - completion_start
            total_time = time.time() - start_time + completion_time
            
            # Calculate average speed
            average_speed_mbps = (total_size / (1024*1024)) / total_time if total_time > 0 else 0

            logger.info(f"✅ SEQUENTIAL MULTIPART COMPLETE: {total_size/(1024**3):.2f}GB in {total_time:.1f}s ({average_speed_mbps:.1f}MB/s)")
            
            return {
                "original_filename": file.filename,
                "content_type": content_type,
                "size": total_size,
                "s3_key": s3_key,
                "s3_url": self.get_public_url(s3_key, content_type),
                "parts_count": len(parts),
                "upload_time_seconds": total_time,
                "average_speed_mbps": round(average_speed_mbps, 2),
                "upload_method": UploadMethod.MULTIPART_SEQUENTIAL.value,
                "chunk_size_mb": chunk_size / (1024*1024)
            }
            
        except Exception as e:
            logger.error(f"❌ ENHANCED MULTIPART FAILED: {str(e)}")
            if upload_id:
                await self.cleanup_failed_upload(s3_key, upload_id)
            return None

    # Keep all existing methods from original code
    def get_public_url(self, s3_key: str, content_type: str = None) -> str:
        """Generate a direct public URL for file access with CORS support for video files."""
        base_url = f"https://{self.bucket_name}.s3.{settings.aws_region}.amazonaws.com/{s3_key}"
        
        # 🔧 FIXED: Use direct URLs for all files to prevent expiration issues
        # Pre-signed URLs expire and cause frontend loading errors
        return base_url
        
        # OLD CODE (causing expiration issues):
        # For video files, use presigned URL to avoid CORB issues
        # if content_type and content_type.startswith('video/'):
        #     return self.generate_presigned_url(s3_key, expires_in=86400, content_type=content_type) or base_url
        
        # For images, use direct URL (no CORB issues)
        # return base_url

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

    async def delete_multiple_objects(self, s3_keys: List[str]) -> Dict[str, List[str]]:
        """Delete multiple objects from S3 and return results."""
        if not s3_keys:
            return {"deleted": [], "errors": []}
        
        try:
            # S3 batch delete supports up to 1000 objects at once
            batch_size = 1000
            deleted_objects = []
            failed_objects = []
            
            for i in range(0, len(s3_keys), batch_size):
                batch_keys = s3_keys[i:i + batch_size]
                
                # Prepare delete request
                delete_objects = {
                    'Objects': [{'Key': key} for key in batch_keys],
                    'Quiet': False
                }
                
                try:
                    loop = asyncio.get_event_loop()
                    response = await loop.run_in_executor(
                        self.executor,
                        lambda: self.s3_client.delete_objects(
                            Bucket=self.bucket_name,
                            Delete=delete_objects
                        )
                    )
                    
                    # Process successful deletions
                    if 'Deleted' in response:
                        deleted_keys = [obj['Key'] for obj in response['Deleted']]
                        deleted_objects.extend(deleted_keys)
                        logger.info(f"Successfully deleted {len(deleted_keys)} objects from S3")
                    
                    # Process errors
                    if 'Errors' in response:
                        for error in response['Errors']:
                            failed_objects.append(error['Key'])
                            logger.error(f"Failed to delete {error['Key']}: {error['Code']} - {error['Message']}")
                    
                except Exception as e:
                    logger.error(f"Batch delete failed for {len(batch_keys)} objects: {str(e)}")
                    failed_objects.extend(batch_keys)
            
            logger.info(f"Bulk delete completed: {len(deleted_objects)} deleted, {len(failed_objects)} failed")
            
            return {
                "deleted": deleted_objects,
                "errors": failed_objects
            }
            
        except Exception as e:
            logger.error(f"Error in bulk delete operation: {str(e)}")
            return {
                "deleted": [],
                "errors": s3_keys
            }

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

    # Directory management methods (keeping existing ones)
    async def create_project_structure(self, project_id: int) -> str:
        """Create the S3 directory structure for a new project."""
        project_path = f"{settings.s3_prefix}{project_id}"
        
        directories = [
            f"{project_path}/",
            f"{project_path}/captures/",
            f"{project_path}/floorplans/"
        ]
        
        for directory in directories:
            try:
                await self.upload_file_object(b"", directory + ".keep")
                logger.info(f"Created S3 directory: {directory}")
            except Exception as e:
                logger.warning(f"Could not create project directory marker {directory}: {e}")
        
        logger.info(f"Successfully created S3 project structure at: {project_path}")
        return project_path

    async def create_capture_structure(self, project_id: int, capture_id: int) -> str:
        """Create the S3 directory structure for a new capture."""
        capture_path = f"{settings.s3_prefix}{project_id}/captures/{capture_id}"
        
        directories = [
            f"{capture_path}/",
            f"{capture_path}/videos/"
        ]
        
        for directory in directories:
            try:
                await self.upload_file_object(b"", directory + ".keep")
            except Exception as e:
                logger.warning(f"Could not create capture directory marker {directory}: {e}")
        
        return capture_path

    # ============ ENHANCED MAIN UPLOAD METHODS ============

    async def upload_file_to_capture_enhanced(
        self, 
        file: UploadFile, 
        project_id: int, 
        capture_id: int, 
        file_type: str,
        progress_callback = None  # 🚀 NEW: Added progress callback parameter
    ) -> Optional[dict]:
        """🚀 ENHANCED: Upload file with concurrent multipart and progress tracking."""
        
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
            if progress_callback:
                progress_callback(0, f"Unsupported file extension: {file_extension}")
            raise ValueError(f"Only Insta360 files are allowed. Unsupported file extension: {file_extension}")

        # Generate S3 key
        timestamp = int(time.time())
        original_name = os.path.splitext(file.filename)[0]
        file_extension = os.path.splitext(file.filename)[1]
        safe_filename = re.sub(r'[^a-zA-Z0-9._-]', '_', original_name)
        s3_key = f"{settings.s3_prefix}{project_id}/captures/{capture_id}/{subfolder}/{safe_filename}_{timestamp}{file_extension}"

        try:
            upload_start_time = time.time()
            
            if progress_callback:
                progress_callback(10, "Creating directory structure...")
            
            # Ensure capture directory exists
            await self.create_capture_structure(project_id, capture_id)
            
            logger.info(f"🚀 ENHANCED UPLOAD START: {file.filename}")
            
            if progress_callback:
                progress_callback(20, "Starting smart upload...")
            
            # Use enhanced smart upload
            upload_result = await self.upload_file_streaming_smart_enhanced(
                file, s3_key, content_type
            )
            
            if not upload_result:
                if progress_callback:
                    progress_callback(0, "Upload failed")
                return None

            if progress_callback:
                progress_callback(95, "Upload completed, finalizing...")

            total_upload_time = time.time() - upload_start_time
            actual_file_size = upload_result["size"]
            
            # Enhanced logging with method used
            file_size_mb = actual_file_size / (1024 * 1024)
            upload_method = upload_result.get("upload_method", "unknown")
            
            logger.info(f"🎉 ENHANCED UPLOAD COMPLETE: {file.filename}")
            logger.info(f"   Size: {file_size_mb:.2f}MB")
            logger.info(f"   Time: {total_upload_time:.2f}s")
            logger.info(f"   Method: {upload_method}")
            if "average_speed_mbps" in upload_result:
                logger.info(f"   Speed: {upload_result['average_speed_mbps']:.1f}MB/s")
            
            if progress_callback:
                progress_callback(100, "Upload completed successfully!")
            
            # Add timing information to result
            upload_result.update({
                "total_upload_time_seconds": round(total_upload_time, 2),
                "file_size_mb": round(file_size_mb, 2)
            })
            
            return upload_result

        except Exception as e:
            total_elapsed = time.time() - upload_start_time
            if progress_callback:
                progress_callback(0, f"Upload failed: {str(e)}")
            logger.error(f"❌ ENHANCED UPLOAD FAILED: {file.filename} after {total_elapsed:.2f}s - {str(e)}")
            return None

    async def upload_large_video_to_capture_enhanced(
        self, 
        file: UploadFile, 
        project_id: int, 
        capture_id: int, 
        file_type: str,
        file_size: int = None,
        progress_callback = None  # 🚀 NEW: Added progress callback parameter
    ) -> Optional[dict]:
        """🚀 ENHANCED: Large video upload with concurrent multipart and progress tracking."""
        
        if not file.filename:
            return None

        # Get actual file size if not provided
        if file_size is None:
            if progress_callback:
                progress_callback(5, "Calculating file size...")
            file_size = await self.get_upload_file_size(file)
        
        file_size_gb = file_size / (1024 * 1024 * 1024)
        logger.info(f"🚀 ENHANCED LARGE VIDEO: {file.filename} ({file_size_gb:.2f}GB)")

        # Add progress callback if provided
        if progress_callback:
            progress_callback(10, f"Starting large video upload ({file_size_gb:.2f}GB)")

        # Validate file size
        if file_size > settings.max_file_size:
            if progress_callback:
                progress_callback(0, f"File size ({file_size_gb:.2f}GB) exceeds maximum allowed")
            raise ValueError(f"File size ({file_size_gb:.2f}GB) exceeds maximum allowed size")

        # Generate S3 key for video
        file_extension = os.path.splitext(file.filename)[1].lower()
        
        if file_extension in settings.insta360_video_extensions:
            subfolder = "videos"
            content_type = "video/mp4"
        else:
            if progress_callback:
                progress_callback(0, "Unsupported file type - only Insta360 videos allowed")
            raise ValueError("Only Insta360 video files are supported for large video upload")

        timestamp = int(time.time())
        original_name = os.path.splitext(file.filename)[0]
        safe_filename = re.sub(r'[^a-zA-Z0-9._-]', '_', original_name)
        s3_key = f"{settings.s3_prefix}{project_id}/captures/{capture_id}/{subfolder}/{safe_filename}_{timestamp}{file_extension}"

        try:
            upload_start_time = time.time()
            
            if progress_callback:
                progress_callback(15, "Creating directory structure...")
            
            # Ensure capture directory exists
            await self.create_capture_structure(project_id, capture_id)
            
            if progress_callback:
                progress_callback(20, "Starting concurrent multipart upload...")
            
            # Use concurrent multipart upload for large videos with progress tracking
            upload_result = await self.upload_file_concurrent_multipart_with_progress(
                file, s3_key, content_type, file_size, progress_callback
            )
            
            if not upload_result:
                if progress_callback:
                    progress_callback(0, "Upload failed")
                return None

            if progress_callback:
                progress_callback(95, "Upload completed, finalizing...")

            total_upload_time = time.time() - upload_start_time
            actual_file_size = upload_result["size"]
            
            logger.info(f"🎉 ENHANCED LARGE VIDEO COMPLETE:")
            logger.info(f"   File: {file.filename}")
            logger.info(f"   Size: {actual_file_size/(1024**3):.2f}GB")
            logger.info(f"   Time: {total_upload_time:.1f}s")
            logger.info(f"   Speed: {upload_result.get('average_speed_mbps', 0):.1f}MB/s")
            logger.info(f"   Parts: {upload_result.get('parts_count', 0)} concurrent")
            logger.info(f"   Chunks: {upload_result.get('chunk_size_mb', 0):.0f}MB each")
            
            if progress_callback:
                progress_callback(100, "Large video upload completed successfully!")
            
            # Add additional metadata
            upload_result.update({
                "total_upload_time_seconds": round(total_upload_time, 2),
                "file_size_gb": round(actual_file_size / (1024**3), 3),
                "upload_efficiency": "high_performance_concurrent"
            })
            
            return upload_result

        except Exception as e:
            if progress_callback:
                progress_callback(0, f"Upload failed: {str(e)}")
            logger.error(f"❌ ENHANCED LARGE VIDEO FAILED: {e}")
            return None
    # 🚀 NEW: Memory-efficient upload for extremely large files
    async def upload_ultra_large_file_streaming(
        self, 
        file: UploadFile, 
        s3_key: str, 
        content_type: str = None,
        file_size: int = None,
        progress_callback = None
    ) -> Optional[Dict]:
        """🚀 NEW: Ultra-optimized streaming upload for files > 5GB with memory management."""
        upload_id = None
        
        try:
            if not content_type:
                content_type = mimetypes.guess_type(s3_key)[0] or 'application/octet-stream'
            
            file_size_gb = (file_size or 0) / (1024**3)
            logger.info(f"🚀 ULTRA STREAMING: {file_size_gb:.2f}GB file")
            
            if progress_callback:
                progress_callback(5, f"Starting ultra-streaming for {file_size_gb:.2f}GB file...")
            
            # 🚀 OPTIMIZED: Larger chunks for ultra-large files to reduce API calls
            chunk_size = min(500 * 1024 * 1024, self.calculate_optimal_chunk_size(file_size or 0))  # Up to 500MB chunks
            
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
            
            if progress_callback:
                progress_callback(10, f"Initialized ultra-streaming with {chunk_size/(1024*1024):.0f}MB chunks...")
            
            # 🚀 OPTIMIZED: Memory-conscious streaming with limited concurrency
            part_number = 1
            parts = []
            total_uploaded = 0
            start_time = time.time()
            
            # Limit concurrency for very large files to prevent memory issues
            limited_concurrency = min(self.max_concurrent_parts, 3)  # Max 3 concurrent for ultra-large
            semaphore = asyncio.Semaphore(limited_concurrency)
            
            await file.seek(0)
            
            # 🚀 NEW: Batch processing to manage memory
            batch_size = 3  # Process 3 parts at a time
            current_batch = []
            
            while True:
                chunk_data = await file.read(chunk_size)
                if not chunk_data:
                    break
                    
                total_uploaded += len(chunk_data)
                
                # Create upload task
                task = self.upload_part_with_retry_and_progress(
                    chunk_data, s3_key, upload_id, part_number, semaphore, 
                    progress_callback, total_uploaded, file_size or total_uploaded
                )
                current_batch.append(task)
                part_number += 1
                
                # Process batch when full or at end
                if len(current_batch) >= batch_size:
                    batch_results = await asyncio.gather(*current_batch)
                    parts.extend([{
                        'ETag': result['ETag'], 
                        'PartNumber': result['PartNumber']
                    } for result in batch_results])
                    current_batch = []
                    
                    # Memory management: force garbage collection
                    import gc
                    gc.collect()
            
            # Process remaining batch
            if current_batch:
                batch_results = await asyncio.gather(*current_batch)
                parts.extend([{
                    'ETag': result['ETag'], 
                    'PartNumber': result['PartNumber']
                } for result in batch_results])
            
            upload_time = time.time() - start_time
            
            if progress_callback:
                progress_callback(90, "Completing ultra-large upload...")
            
            # Complete multipart upload
            completion_start = time.time()
            await asyncio.wait_for(
                loop.run_in_executor(
                    self.executor,
                    lambda: self.s3_client.complete_multipart_upload(
                        Bucket=self.bucket_name,
                        Key=s3_key,
                        UploadId=upload_id,
                        MultipartUpload={'Parts': sorted(parts, key=lambda x: x['PartNumber'])}
                    )
                ),
                timeout=600  # 10 minute timeout for completion
            )
            
            completion_time = time.time() - completion_start
            total_time = upload_time + completion_time
            average_speed_mbps = (total_uploaded / (1024*1024)) / total_time if total_time > 0 else 0
            
            logger.info(f"🎉 ULTRA STREAMING COMPLETE:")
            logger.info(f"   Size: {total_uploaded/(1024**3):.2f}GB")
            logger.info(f"   Parts: {len(parts)} (batch processed)")
            logger.info(f"   Total time: {total_time:.1f}s")
            logger.info(f"   Average speed: {average_speed_mbps:.1f}MB/s")
            
            if progress_callback:
                progress_callback(100, "Ultra-large upload completed successfully!")
            
            return {
                "original_filename": file.filename,
                "content_type": content_type,
                "size": total_uploaded,
                "s3_key": s3_key,
                "s3_url": self.get_public_url(s3_key, content_type),
                "parts_count": len(parts),
                "upload_time_seconds": total_time,
                "average_speed_mbps": round(average_speed_mbps, 2),
                "upload_method": "ultra_streaming",
                "chunk_size_mb": chunk_size / (1024*1024),
                "memory_optimized": True
            }
            
        except Exception as e:
            logger.error(f"❌ ULTRA STREAMING FAILED: {str(e)}")
            if progress_callback:
                progress_callback(0, f"Ultra-streaming failed: {str(e)}")
            if upload_id:
                await self.cleanup_failed_upload(s3_key, upload_id)
            return None

    async def delete_project_directory(self, project_id: int) -> Dict[str, Any]:
        """🚀 NEW: Delete entire project directory structure from S3."""
        try:
            project_prefix = f"{settings.s3_prefix}{project_id}/"
            logger.info(f"🗑️ DELETING PROJECT DIRECTORY: {project_prefix}")
            
            # List all objects in the project directory
            loop = asyncio.get_event_loop()
            
            # Get all objects with the project prefix
            objects_to_delete = []
            paginator = self.s3_client.get_paginator('list_objects_v2')
            
            async def list_objects():
                page_iterator = paginator.paginate(
                    Bucket=self.bucket_name,
                    Prefix=project_prefix
                )
                
                object_keys = []
                for page in page_iterator:
                    if 'Contents' in page:
                        for obj in page['Contents']:
                            object_keys.append(obj['Key'])
                return object_keys
            
            # Execute listing in thread pool
            object_keys = await loop.run_in_executor(self.executor, lambda: [
                obj['Key'] for page in paginator.paginate(
                    Bucket=self.bucket_name,
                    Prefix=project_prefix
                ) for obj in page.get('Contents', [])
            ])
            
            if not object_keys:
                logger.info(f"✅ No objects found in project directory: {project_prefix}")
                return {
                    "success": True,
                    "objects_deleted": 0,
                    "message": "No objects found to delete"
                }
            
            logger.info(f"📋 Found {len(object_keys)} objects to delete in project {project_id}")
            
            # Delete objects in batches using existing method
            delete_result = await self.delete_multiple_objects(object_keys)
            
            deleted_count = len(delete_result.get('deleted', []))
            failed_count = len(delete_result.get('errors', []))
            
            if failed_count > 0:
                logger.warning(f"⚠️ PROJECT DELETION PARTIAL: {deleted_count} deleted, {failed_count} failed")
                return {
                    "success": False,
                    "objects_deleted": deleted_count,
                    "objects_failed": failed_count,
                    "failed_objects": delete_result.get('errors', []),
                    "message": f"Partially deleted project directory. {failed_count} objects failed."
                }
            else:
                logger.info(f"✅ PROJECT DELETION COMPLETE: {deleted_count} objects deleted")
                return {
                    "success": True,
                    "objects_deleted": deleted_count,
                    "objects_failed": 0,
                    "message": f"Successfully deleted entire project directory ({deleted_count} objects)"
                }
                
        except Exception as e:
            logger.error(f"❌ PROJECT DIRECTORY DELETION FAILED: {str(e)}")
            return {
                "success": False,
                "objects_deleted": 0,
                "objects_failed": 0,
                "error": str(e),
                "message": f"Failed to delete project directory: {str(e)}"
            }

    # Add missing method for compatibility
    async def delete_file_by_s3_key(self, s3_key: str) -> bool:
        """Delete a file by its S3 key."""
        return await self.delete_single_object(s3_key)
    async def upload_file_concurrent_multipart_with_progress(
        self, 
        file: UploadFile, 
        s3_key: str, 
        content_type: str = None,
        file_size: int = None,
        progress_callback = None
    ) -> Optional[Dict]:
        """🚀 NEW: Concurrent multipart upload with detailed progress tracking."""
        upload_id = None
        
        try:
            if not content_type:
                content_type = mimetypes.guess_type(s3_key)[0] or 'application/octet-stream'
            
            # Calculate optimal chunk size
            chunk_size = self.calculate_optimal_chunk_size(file_size or 0)
            logger.info(f"🔧 CONCURRENT UPLOAD: Using {chunk_size/(1024*1024):.0f}MB chunks with max {self.max_concurrent_parts} concurrent")
            
            if progress_callback:
                progress_callback(25, f"Initializing multipart upload with {chunk_size/(1024*1024):.0f}MB chunks...")
            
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
            logger.info(f"📤 Multipart upload initialized: {upload_id[:8]}...")
            
            if progress_callback:
                progress_callback(30, "Reading file and creating upload tasks...")
            
            # Create semaphore for concurrent uploads
            semaphore = asyncio.Semaphore(self.max_concurrent_parts)
            
            # Stream and upload chunks concurrently
            part_number = 1
            upload_tasks = []
            total_size = 0
            
            await file.seek(0)
            
            # Read and create upload tasks
            while True:
                chunk_data = await file.read(chunk_size)
                if not chunk_data:
                    break
                    
                total_size += len(chunk_data)
                
                # Create upload task with progress tracking
                task = self.upload_part_with_retry_and_progress(
                    chunk_data, s3_key, upload_id, part_number, semaphore, 
                    progress_callback, total_size, file_size or total_size
                )
                upload_tasks.append(task)
                part_number += 1
            
            total_parts = len(upload_tasks)
            logger.info(f"📦 Uploading {total_parts} parts concurrently...")
            
            if progress_callback:
                progress_callback(35, f"Starting concurrent upload of {total_parts} parts...")
            
            # Execute all uploads concurrently with progress tracking
            start_time = time.time()
            parts_results = await asyncio.gather(*upload_tasks)
            upload_time = time.time() - start_time
            
            if progress_callback:
                progress_callback(90, "All parts uploaded, completing multipart upload...")
            
            # Sort parts by part number (important for S3)
            parts_for_completion = sorted([
                {'ETag': part['ETag'], 'PartNumber': part['PartNumber']} 
                for part in parts_results
            ], key=lambda x: x['PartNumber'])
            
            # Calculate average speed
            average_speed_mbps = (total_size / (1024*1024)) / upload_time if upload_time > 0 else 0
            
            logger.info(f"✅ All parts uploaded in {upload_time:.1f}s (avg: {average_speed_mbps:.1f}MB/s)")
            
            # Complete multipart upload
            completion_start = time.time()
            await asyncio.wait_for(
                loop.run_in_executor(
                    self.executor,
                    lambda: self.s3_client.complete_multipart_upload(
                        Bucket=self.bucket_name,
                        Key=s3_key,
                        UploadId=upload_id,
                        MultipartUpload={'Parts': parts_for_completion}
                    )
                ),
                timeout=300  # 5 minute timeout
            )
            
            completion_time = time.time() - completion_start
            total_time = upload_time + completion_time
            
            # Calculate statistics
            total_size_actual = sum(part['Size'] for part in parts_results)
            average_part_time = sum(part['UploadTime'] for part in parts_results) / len(parts_results)
            
            logger.info(f"🎉 CONCURRENT UPLOAD COMPLETE:")
            logger.info(f"   Size: {total_size_actual/(1024**3):.2f}GB")
            logger.info(f"   Parts: {len(parts_results)} concurrent")
            logger.info(f"   Upload time: {upload_time:.1f}s")
            logger.info(f"   Completion time: {completion_time:.1f}s") 
            logger.info(f"   Total time: {total_time:.1f}s")
            logger.info(f"   Average speed: {average_speed_mbps:.1f}MB/s")
            logger.info(f"   Time savings: ~{(average_part_time * len(parts_results) - upload_time):.1f}s vs sequential")
            
            return {
                "original_filename": file.filename,
                "content_type": content_type,
                "size": total_size_actual,
                "s3_key": s3_key,
                "s3_url": self.get_public_url(s3_key, content_type),
                "parts_count": len(parts_results),
                "upload_time_seconds": upload_time,
                "completion_time_seconds": completion_time,
                "total_time_seconds": total_time,
                "average_speed_mbps": round(average_speed_mbps, 2),
                "upload_method": UploadMethod.MULTIPART_CONCURRENT.value,
                "concurrent_parts": self.max_concurrent_parts,
                "chunk_size_mb": chunk_size / (1024*1024)
            }
            
        except asyncio.TimeoutError:
            logger.error("⏰ CONCURRENT UPLOAD TIMEOUT")
            if progress_callback:
                progress_callback(0, "Upload timeout - please try again")
            if upload_id:
                await self.cleanup_failed_upload(s3_key, upload_id)
            return None
        except Exception as e:
            logger.error(f"❌ CONCURRENT UPLOAD FAILED: {str(e)}")
            if progress_callback:
                progress_callback(0, f"Upload failed: {str(e)}")
            if upload_id:
                await self.cleanup_failed_upload(s3_key, upload_id)
            return None

    async def upload_part_with_retry_and_progress(
        self, 
        chunk_data: bytes, 
        s3_key: str, 
        upload_id: str, 
        part_number: int,
        semaphore: asyncio.Semaphore,
        progress_callback = None,
        current_total_size: int = 0,
        expected_total_size: int = 0
    ) -> Dict:
        """Upload a single part with retry logic and progress tracking."""
        async with semaphore:  # Limit concurrent uploads
            for attempt in range(self.max_retries):
                try:
                    start_time = time.time()
                    
                    # Upload the part
                    loop = asyncio.get_event_loop()
                    response = await loop.run_in_executor(
                        self.executor,
                        lambda: self.s3_client.upload_part(
                            Bucket=self.bucket_name,
                            Key=s3_key,
                            PartNumber=part_number,
                            UploadId=upload_id,
                            Body=chunk_data
                        )
                    )
                    
                    # Update progress if callback provided
                    if progress_callback and expected_total_size > 0:
                        # Calculate rough progress (35% to 90% of total progress reserved for upload)
                        upload_progress = (current_total_size / expected_total_size) * 55  # 55% range
                        total_progress = 35 + upload_progress  # Start from 35%
                        progress_callback(
                            min(90, total_progress), 
                            f"Uploading part {part_number}..."
                        )
                    
                    # Log successful upload
                    upload_time = time.time() - start_time
                    chunk_size_mb = len(chunk_data) / (1024*1024)
                    speed_mbps = chunk_size_mb / upload_time if upload_time > 0 else 0
                    
                    if part_number % 5 == 0 or attempt > 0:  # Log every 5th part or retries
                        logger.info(f"✅ Part {part_number}: {chunk_size_mb:.1f}MB in {upload_time:.1f}s ({speed_mbps:.1f}MB/s) [attempt {attempt + 1}]")
                    
                    return {
                        'ETag': response['ETag'],
                        'PartNumber': part_number,
                        'Size': len(chunk_data),
                        'UploadTime': upload_time
                    }
                    
                except Exception as e:
                    if attempt == self.max_retries - 1:
                        logger.error(f"❌ Part {part_number} failed after {self.max_retries} attempts: {str(e)}")
                        if progress_callback:
                            progress_callback(0, f"Part {part_number} failed after {self.max_retries} attempts")
                        raise
                    else:
                        delay = self.retry_delay_base ** attempt
                        logger.warning(f"⚠️ Part {part_number} failed (attempt {attempt + 1}), retrying in {delay}s: {str(e)}")
                        if progress_callback:
                            progress_callback(None, f"Part {part_number} failed, retrying...")
                        await asyncio.sleep(delay)

    async def download_file_to_local(self, s3_key: str, local_path: str) -> bool:
        """Download a file from S3 to local filesystem."""
        try:
            # Ensure local directory exists
            local_dir = os.path.dirname(local_path)
            if local_dir:
                os.makedirs(local_dir, exist_ok=True)
            
            loop = asyncio.get_event_loop()
            await loop.run_in_executor(
                self.executor,
                lambda: self.s3_client.download_file(
                    Bucket=self.bucket_name,
                    Key=s3_key,
                    Filename=local_path
                )
            )
            
            # Verify file was downloaded
            if os.path.exists(local_path) and os.path.getsize(local_path) > 0:
                file_size_mb = os.path.getsize(local_path) / (1024 * 1024)
                logger.info(f"Successfully downloaded S3 file {s3_key} to {local_path} ({file_size_mb:.2f}MB)")
                return True
            else:
                logger.error(f"Downloaded file {local_path} is empty or doesn't exist")
                return False
                
        except Exception as e:
            logger.error(f"Error downloading S3 file {s3_key} to {local_path}: {str(e)}")
            return False

    def configure_bucket_cors(self):
        """Configure S3 bucket CORS settings for video playback."""
        try:
            cors_configuration = {
                'CORSRules': [
                    {
                        'AllowedHeaders': ['*'],
                        'AllowedMethods': ['GET', 'HEAD'],
                        'AllowedOrigins': ['*'],  # In production, specify your domain
                        'ExposeHeaders': ['ETag', 'Content-Length', 'Content-Type'],
                        'MaxAgeSeconds': 86400
                    }
                ]
            }
            
            self.s3_client.put_bucket_cors(
                Bucket=self.bucket_name,
                CORSConfiguration=cors_configuration
            )
            logger.info(f"✅ S3 bucket CORS configured for {self.bucket_name}")
            return True
        except Exception as e:
            logger.error(f"❌ Failed to configure S3 bucket CORS: {str(e)}")
            return False

    def check_bucket_cors(self):
        """Check if S3 bucket has proper CORS configuration."""
        try:
            response = self.s3_client.get_bucket_cors(Bucket=self.bucket_name)
            cors_rules = response.get('CORSRules', [])
            
            for rule in cors_rules:
                if '*' in rule.get('AllowedOrigins', []) and 'GET' in rule.get('AllowedMethods', []):
                    logger.info(f"✅ S3 bucket CORS properly configured")
                    return True
            
            logger.warning(f"⚠️ S3 bucket CORS may need configuration")
            return False
        except Exception as e:
            logger.warning(f"⚠️ Could not check S3 bucket CORS: {str(e)}")
            return False

# Create enhanced global instance
enhanced_s3_manager = EnhancedS3Manager()

# Keep backward compatibility
s3_manager = enhanced_s3_manager