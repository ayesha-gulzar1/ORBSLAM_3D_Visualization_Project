import boto3
from settings import settings
import sys

def configure_s3_cors():
    """Configure CORS for S3 bucket to allow Pannellum access"""
    try:
        print(f"Configuring CORS for bucket: {settings.s3_bucket_name}")
        print(f"Using region: {settings.aws_region}")
        
        # Use existing AWS credentials from settings
        s3_client = boto3.client(
            's3',
            aws_access_key_id=settings.aws_access_key_id,
            aws_secret_access_key=settings.aws_secret_access_key,
            region_name=settings.aws_region
        )
        
        cors_configuration = {
            'CORSRules': [
                {
                    'AllowedHeaders': ['*'],
                    'AllowedMethods': ['GET', 'HEAD'],
                    'AllowedOrigins': ['*'],
                    'ExposeHeaders': [
                        'ETag',
                        'Content-Length',
                        'Content-Type',
                        'Last-Modified',
                        'Accept-Ranges'
                    ],
                    'MaxAgeSeconds': 86400
                }
            ]
        }
        
        # Apply CORS configuration
        s3_client.put_bucket_cors(
            Bucket=settings.s3_bucket_name,
            CORSConfiguration=cors_configuration
        )
        
        print("✅ CORS configured successfully!")
        
        # Verify configuration
        response = s3_client.get_bucket_cors(Bucket=settings.s3_bucket_name)
        print("CORS rules applied:")
        for rule in response['CORSRules']:
            print(f"  - Methods: {rule['AllowedMethods']}")
            print(f"  - Origins: {rule['AllowedOrigins']}")
        
        return True
        
    except Exception as e:
        print(f"❌ Error configuring CORS: {str(e)}")
        print("Make sure your AWS credentials have S3 permissions")
        return False

if __name__ == "__main__":
    print("Starting S3 CORS configuration...")
    configure_s3_cors()