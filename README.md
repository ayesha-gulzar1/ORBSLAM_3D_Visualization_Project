# AiBimZ

AiBimZ is a cutting-edge platform that revolutionizes construction project monitoring by seamlessly integrating AI, BIM (Building Information Modeling), and real-time data analytics. Our platform provides end-to-end solutions for construction intelligence, enabling smarter decision-making and enhanced project outcomes.

## 🚀 Features

- **User Management System**: JWT-based authentication with admin access control
- **Project Management**: Create, update, and manage construction projects with detailed metadata
- **Capture Management**: Upload and manage Insta360 camera captures (.insp/.insv files) with optimized AWS S3 storage
- **Advanced Video Stitching**: High-performance Insta360 video stitching with Linux MediaSDK support
- **Floor Plan Management**: Upload and manage project floor plans (PDF, JPEG, PNG) with advanced image processing
- **Optimized File Storage**: Enhanced AWS S3 integration with multipart uploads, concurrent processing, and ultra-streaming for large files
- **Performance Monitoring**: Real-time progress tracking, memory optimization, and system resource management
- **Real-time API**: FastAPI-based REST API with comprehensive OpenAPI documentation
- **Database Management**: PostgreSQL with SQLAlchemy ORM and Alembic migrations
- **Security**: JWT token authentication with bcrypt password hashing

## 🛠️ Technical Stack

- **Backend Framework**: FastAPI (Python) with CORS middleware
- **Database**: PostgreSQL with SQLAlchemy ORM and Alembic migrations
- **Authentication**: JWT tokens with bcrypt password hashing and admin access control
- **File Storage**: AWS S3 with optimized multipart uploads and concurrent processing
- **Image Processing**: Pillow for image manipulation, PyMuPDF for PDF handling
- **Video Processing**: Insta360 MediaSDK (Linux) with headless display support and performance optimization
- **Performance Optimization**: Multi-threaded processing, memory management, and system resource monitoring
- **API Documentation**: OpenAPI (Swagger UI) with automatic generation at `/docs` and `/redoc`
- **Database Migrations**: Alembic for schema versioning and database management
- **Logging**: Colorlog for structured logging with performance monitoring
- **Configuration**: Pydantic Settings with dynamic environment detection and optimization

## 📋 Prerequisites

- Python 3.8+
- PostgreSQL database
- AWS S3 bucket and credentials
- Virtual environment (recommended)
- **Linux Operating System** (Ubuntu/Debian recommended)
- **Insta360 MediaSDK for Linux** (see SDK Setup section below)
- **System Dependencies**: CUDA 11.1, g++ compiler, build-essential

## 🔧 Installation

1. **Clone the repository:**

   ```bash
   git clone https://github.com/yourusername/aibimz.git
   cd aibimz
   ```
2. **Create and activate virtual environment:**

   ```bash
   python -m venv venv
   source venv/bin/activate  # On Windows: venv\Scripts\activate
   ```
3. **Install dependencies:**

   ```bash
   pip install -r requirements.txt
   ```
4. **Set up environment variables:**
   Create a `.env` file in the project root with the following variables:

   ```bash
   # Database Configuration
   DB_INSTANCE=localhost:5432
   DB_USER=your_db_user
   DB_PASSWORD=your_db_password
   DB_DATABASE=aibimz

   # AWS S3 Configuration
   AWS_ACCESS_KEY_ID=your_aws_access_key
   AWS_SECRET_ACCESS_KEY=your_aws_secret_key
   AWS_REGION=us-east-1
   S3_BUCKET_NAME=your_s3_bucket_name
   S3_PREFIX=myprojects/

   # Admin Credentials (required for authentication)
   ADMIN_EMAIL=admin123@gmail.com
   ADMIN_PASSWORD=admin123
   ADMIN_TOKEN=aibimz_admin_token_123456
   
   # Performance Optimization Settings (optional)
   UPLOAD_MAX_CONCURRENT_PARTS=10
   UPLOAD_CHUNK_SIZE_MB=200
   STITCHING_CPU_THREADS=4
   UPLOAD_MEMORY_OPT=true
   ```
5. **Run database migrations:**

   ```bash
   alembic upgrade head
   ```
6. **Start the server:**

   ```bash
   uvicorn main:app --reload --host 0.0.0.0 --port 8000
   ```

## 🎥 Insta360 SDK Setup

AiBimZ is optimized for Linux systems and uses the Insta360 MediaSDK for high-performance video stitching. The system automatically detects your operating system and SDK installation.

### Linux SDK Setup (Primary Platform)

1. **Install the SDK package** (recommended):
   ```bash
   cd linux-sdk/MediaSDK-3.0.1
   sudo dpkg -i libMediaSDK-dev-3.0.1.2-20250418_153137-amd64.deb
   ```

2. **Or compile from source**:
   ```bash
   # Use the provided compilation script
   ./compile_linux_sdk.sh
   
   # Or compile manually:
   cd linux-sdk/MediaSDK-3.0.1/example
   g++ main.cc -std=c++11 -lMediaSDK -o testSDKDemo
   mkdir -p ../bin
   cp testSDKDemo ../bin/
   chmod +x ../bin/testSDKDemo
   ```

3. **Requirements for Linux compilation**:
   - CUDA 11.1
   - g++ (Ubuntu 9.4.0 or later)
   - build-essential package

4. **Structure**: The Linux SDK should have this structure:
   ```
   linux-sdk/
   └── MediaSDK-3.0.1/
       ├── bin/
       │   └── testSDKDemo (or stitcherSDKTest)
       ├── example/
       │   ├── main.cc
       │   └── realtime_stitcher_demo.cc
       └── modelfile/
           └── (model files)
   ```

### SDK Verification & Performance Features

The system automatically:
- **Auto-detects Linux OS** and configures optimal SDK paths
- **Verifies SDK installation** with system-installed or project-local MediaSDK
- **Optimizes performance** with CPU threading and memory management
- **Enables headless processing** with Xvfb or software rendering fallback
- **Provides detailed logging** for troubleshooting and monitoring

### Advanced Performance Features

- **🚀 Multi-threaded Processing**: Automatic CPU core detection and optimal thread allocation
- **🚀 Memory Optimization**: Dynamic memory management with 15% RAM reservation
- **🚀 Headless Display Support**: Xvfb integration for server environments
- **🚀 Progress Monitoring**: Real-time stitching progress tracking and status updates
- **🚀 Concurrent Job Management**: Multiple stitching jobs with resource management

### Troubleshooting

**Linux SDK Issues**:
- Verify CUDA 11.1 installation: `nvcc --version`
- Check g++ compiler: `g++ --version` (Ubuntu 9.4.0+ required)
- Ensure MediaSDK is installed: `dpkg -l | grep MediaSDK`
- Test SDK executable: `which MediaSDKTest` or `which testSDKDemo`
- Check system resources: Use the optimization test script `python test_optimizations.py`

**Performance Optimization**:
- Monitor system resources during stitching operations
- Adjust `STITCHING_CPU_THREADS` environment variable based on your CPU
- Enable ultra-streaming for files >5GB with `UPLOAD_ULTRA_THRESHOLD_GB`
- Use the built-in performance monitoring and logging features

## 🌐 API Documentation

Once the server is running, access the comprehensive API documentation at:

- **Swagger UI**: `http://localhost:8000/docs`
- **ReDoc**: `http://localhost:8000/redoc`

### Available API Endpoints

- **Users** (`/api/users`): JWT authentication and admin management
- **Projects** (`/api/projects`): Project creation, updates, and file management
- **Captures** (`/api/captures`): Insta360 capture upload, processing, and management
- **Floor Plans** (`/api/floor-plans`): Floor plan upload, processing, and management
- **Stitching** (`/stitching`): Advanced video stitching operations, status monitoring, and progress tracking

## 📊 Project Structure

```
AIBIMZ-EvrenAI/
├── alembic/               # Database migrations
│   ├── versions/          # Migration files
│   └── env.py            # Migration environment
├── api/                   # API endpoints
│   ├── users.py          # JWT authentication endpoints
│   ├── projects.py       # Project management endpoints
│   ├── captures.py       # Capture upload and processing endpoints
│   ├── floorplans.py     # Floor plan management endpoints
│   └── stitching.py      # Video stitching and status endpoints
├── models/                # Pydantic data models
│   ├── users.py          # User authentication models
│   ├── projects.py       # Project and capture models
│   └── floorplans.py     # Floor plan models
├── utils/                 # Utility functions and optimizations
│   ├── auth_helpers.py   # JWT authentication utilities
│   ├── s3_helpers.py     # Enhanced AWS S3 integration with optimizations
│   ├── insta360_processor.py # Optimized Insta360 video processing
│   └── logger.py         # Structured logging configuration
├── linux-sdk/             # Insta360 MediaSDK for Linux
├── logs/                  # Application logs
├── main.py               # FastAPI application entry point
├── database.py           # Database configuration
├── settings.py           # Enhanced application settings with optimization
├── tables.py             # SQLAlchemy table definitions with stitching support
├── optimization_config.py # Performance optimization configurations
├── test_optimizations.py # Optimization testing and validation
├── requirements.txt      # Project dependencies
└── alembic.ini          # Alembic configuration
```

## 🎯 Implementation Status

### ✅ Completed Features

- [X] **Core Infrastructure Setup**
  - [X] FastAPI application with CORS middleware and OpenAPI documentation
  - [X] PostgreSQL database integration with SQLAlchemy ORM
  - [X] Alembic database migrations with comprehensive schema
  - [X] Dynamic environment-based configuration management with OS detection

- [X] **Advanced User Management System**
  - [X] JWT token-based authentication with admin access control
  - [X] Secure password hashing with bcrypt
  - [X] Admin user auto-creation and management
  - [X] Role-based access control with user permissions

- [X] **Enhanced Project Management**
  - [X] Project creation, updates, and metadata management
  - [X] Optimized project file upload to AWS S3 with multipart support
  - [X] Project listing, retrieval, and comprehensive CRUD operations
  - [X] Project-based file organization and management

- [X] **Advanced Capture Management**
  - [X] Insta360 file upload (.insp/.insv) with validation
  - [X] Enhanced capture initialization and processing workflow
  - [X] Real-time progress tracking and status monitoring
  - [X] Optimized AWS S3 integration with concurrent uploads
  - [X] Auto-stitching workflow with job queue management

- [X] **Comprehensive Floor Plan Management**
  - [X] Multi-format floor plan upload (PDF, JPEG, PNG)
  - [X] Advanced image processing with Pillow and PyMuPDF
  - [X] Floor plan CRUD operations with metadata
  - [X] Image dimension extraction and processing

- [X] **Optimized File Storage & Processing**
  - [X] Enhanced AWS S3 integration with performance optimizations
  - [X] Advanced multipart uploads with concurrent processing
  - [X] Ultra-streaming support for large files (>5GB)
  - [X] Memory-optimized uploads with progress tracking
  - [X] Comprehensive file type validation and security

- [X] **High-Performance Video Stitching**
  - [X] Linux Insta360 MediaSDK integration with headless support
  - [X] Multi-threaded video processing with CPU optimization
  - [X] Real-time progress monitoring and status updates
  - [X] Concurrent stitching job management
  - [X] Memory management with automatic resource allocation
  - [X] Headless display support (Xvfb) for server environments

- [X] **Performance Optimization & Monitoring**
  - [X] System resource monitoring (CPU, memory, disk)
  - [X] Dynamic thread allocation based on system capabilities
  - [X] Performance testing and validation suite
  - [X] Optimization configuration management
  - [X] Real-time performance logging and metrics

### 🔄 Current Development Focus

- [ ] **Advanced Analytics & AI Integration**
  - [ ] AI-powered project insights and analytics
  - [ ] Construction progress tracking algorithms
  - [ ] Delay prediction and risk assessment models
  - [ ] Automated quality control and safety monitoring

- [ ] **Real-time Monitoring & Notifications**
  - [ ] Live construction progress tracking
  - [ ] WebSocket integration for real-time updates
  - [ ] Push notifications for project milestones
  - [ ] Dashboard with live metrics and KPIs

### 📋 Future Roadmap

- [ ] **BIM Integration & 3D Processing**
  - [ ] 3D model integration and visualization
  - [ ] BIM data synchronization and comparison
  - [ ] Point cloud generation from 360° videos
  - [ ] 3D progress tracking and measurements

- [ ] **Computer Vision & Machine Learning**
  - [ ] Automated construction progress detection
  - [ ] Quality control automation with AI
  - [ ] Safety monitoring and incident detection
  - [ ] Object recognition and tracking in 360° videos

- [ ] **Enhanced User Experience**
  - [ ] Web-based dashboard for project monitoring
  - [ ] Mobile application for field operations
  - [ ] Advanced reporting and export features
  - [ ] Multi-tenant support for enterprise clients

## 🔒 Security Features

- **JWT Authentication**: Secure token-based authentication with admin access control
- **Password Security**: bcrypt hashing with salt for secure password storage
- **Input Validation**: Comprehensive Pydantic models for data validation
- **File Security**: AWS S3 with secure access policies and file type validation
- **CORS Protection**: Configurable CORS middleware for cross-origin requests
- **Role-based Access**: Admin role management with permission controls
- **Secure File Uploads**: File type validation and secure S3 storage with signed URLs

## 🚀 Getting Started

1. **Quick Start**: Follow the installation steps above to set up your environment
2. **Admin Authentication**: Use the configured admin credentials from your `.env` file
3. **Create Projects**: Start by creating a project to organize your captures and floor plans
4. **Upload Insta360 Files**: Upload .insv video files for processing and stitching
5. **Monitor Progress**: Use the stitching endpoints to track video processing status
6. **API Testing**: Access comprehensive API documentation at `/docs` and `/redoc`

## 🧪 Testing & Optimization

Run the optimization test suite to validate system performance:

```bash
python test_optimizations.py
```

This will test:
- System resource availability (CPU, memory, disk)
- S3 upload configuration and performance
- Insta360 SDK installation and functionality
- Stitching configuration and optimization settings
- Performance benchmarks and recommendations

## 📈 Performance Monitoring

The system includes built-in performance monitoring:

- **Real-time Progress Tracking**: Monitor stitching progress and system resources
- **Memory Management**: Automatic memory optimization for large file processing
- **CPU Optimization**: Dynamic thread allocation based on system capabilities
- **Upload Performance**: Concurrent multipart uploads with progress tracking
- **System Metrics**: CPU, memory, and disk usage monitoring during operations

## 🛠️ Optimization Configuration

Customize performance settings via environment variables:

```bash
# Upload Optimization
UPLOAD_MAX_CONCURRENT_PARTS=10    # Concurrent upload parts
UPLOAD_CHUNK_SIZE_MB=200          # Chunk size for multipart uploads
UPLOAD_MEMORY_OPT=true            # Enable memory optimization

# Stitching Optimization  
STITCHING_CPU_THREADS=4           # CPU threads for stitching
STITCHING_OUTPUT_WIDTH=1920       # Output video width
STITCHING_OUTPUT_HEIGHT=960       # Output video height
STITCHING_BITRATE=12000000        # Video bitrate

# Ultra-streaming for large files
UPLOAD_ULTRA_THRESHOLD_GB=5.0     # Enable ultra-streaming for files >5GB
```
