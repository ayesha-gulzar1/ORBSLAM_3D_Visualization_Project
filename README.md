# AiBimZ

AiBimZ is a cutting-edge platform that revolutionizes construction project monitoring by seamlessly integrating AI, BIM (Building Information Modeling), and real-time data analytics. Our platform provides end-to-end solutions for construction intelligence, enabling smarter decision-making and enhanced project outcomes.

## 🚀 Features

- **User Management System**: Complete user registration, authentication, and role-based access control
- **Project Management**: Create, update, and manage construction projects with detailed metadata
- **Capture Management**: Upload and manage Insta360 camera captures (.insp/.insv files) with AWS S3 storage
- **Video Stitching**: Advanced Insta360 video stitching with support for both Windows and Linux SDKs
- **Floor Plan Management**: Upload and manage project floor plans (PDF, JPEG, PNG) with image processing
- **File Storage**: Secure AWS S3 integration for scalable file storage and retrieval
- **Real-time API**: FastAPI-based REST API with automatic OpenAPI documentation
- **Database Management**: PostgreSQL with Alembic migrations for data persistence
- **Security**: JWT-based authentication with bcrypt password hashing

## 🛠️ Technical Stack

- **Backend Framework**: FastAPI (Python)
- **Database**: PostgreSQL with SQLAlchemy ORM
- **Authentication**: JWT tokens with bcrypt password hashing
- **File Storage**: AWS S3 for scalable cloud storage
- **Image Processing**: Pillow for image manipulation, PyMuPDF for PDF handling
- **Video Processing**: Insta360 MediaSDK for 360° video stitching
- **API Documentation**: OpenAPI (Swagger UI) with automatic generation
- **Database Migrations**: Alembic for schema versioning
- **Logging**: Colorlog for structured logging
- **Configuration**: Pydantic Settings with environment variable support

## 📋 Prerequisites

- Python 3.8+
- PostgreSQL database
- AWS S3 bucket and credentials
- Virtual environment (recommended)
- **Insta360 MediaSDK** (see SDK Setup section below)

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

   # Admin Credentials (optional - defaults provided)
   ADMIN_EMAIL=admin123@gmail.com
   ADMIN_PASSWORD=admin123
   ADMIN_TOKEN=aibimz_admin_token_123456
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

AiBimZ supports both Windows and Linux Insta360 MediaSDK for video stitching. The system automatically detects your operating system and uses the appropriate SDK.

### Windows SDK Setup

1. **SDK Location**: Place the Windows Insta360 MediaSDK in the `sdk/` directory
2. **Structure**: Ensure the SDK has the following structure:
   ```
   sdk/
   └── MediaSDK/
       └── bin/
           ├── MediaSDKTest.exe
           ├── main.exe
           └── (other executables)
   ```
3. **Verification**: The system will automatically detect and verify the Windows SDK

### Linux SDK Setup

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

### SDK Verification

The system automatically:
- Detects your operating system (Windows/Linux)
- Selects the appropriate SDK path (`sdk/` for Windows, `linux-sdk/` for Linux)
- Verifies SDK installation and executable availability
- Provides helpful error messages if setup is incomplete

### Troubleshooting

**Windows Issues**:
- Ensure `MediaSDKTest.exe` or `main.exe` exists in `sdk/MediaSDK/bin/`
- Check that all required model files are present

**Linux Issues**:
- Verify CUDA 11.1 is installed: `nvcc --version`
- Check g++ version: `g++ --version`
- Ensure MediaSDK library is installed: `dpkg -l | grep MediaSDK`
- Try the compilation script: `./compile_linux_sdk.sh`

## 🌐 API Documentation

Once the server is running, access the comprehensive API documentation at:

- **Swagger UI**: `http://localhost:8000/docs`
- **ReDoc**: `http://localhost:8000/redoc`

### Available API Endpoints

- **Users** (`/users`): User registration, authentication, and management
- **Projects** (`/projects`): Project creation, updates, and file management
- **Captures** (`/captures`): Insta360 capture upload and management
- **Floor Plans** (`/floor-plans`): Floor plan upload and management
- **Stitching** (`/stitching`): Video stitching operations and status

## 📊 Project Structure

```
AIBIMZ-EvrenAI/
├── alembic/            # Database migrations
│   ├── versions/       # Migration files
│   └── env.py         # Migration environment
├── api/                # API endpoints
│   ├── users.py       # User management endpoints
│   ├── projects.py    # Project management endpoints
│   ├── captures.py    # Capture management endpoints
│   └── floorplans.py  # Floor plan management endpoints
├── models/             # Pydantic data models
│   ├── users.py       # User models
│   ├── projects.py    # Project models
│   └── floorplans.py  # Floor plan models
├── utils/              # Utility functions
│   ├── auth_helpers.py # Authentication utilities
│   ├── s3_helpers.py  # AWS S3 integration
│   └── logger.py      # Logging configuration
├── logs/              # Application logs
├── main.py            # FastAPI application entry point
├── database.py        # Database configuration
├── settings.py        # Application settings
├── tables.py          # SQLAlchemy table definitions
├── requirements.txt   # Project dependencies
└── alembic.ini       # Alembic configuration
```

## 🎯 Implementation Status

### ✅ Completed Features

- [X] **Core Infrastructure Setup**

  - [X] FastAPI application with CORS middleware
  - [X] PostgreSQL database integration with SQLAlchemy
  - [X] Alembic database migrations
  - [X] Environment-based configuration management
- [X] **User Management System**

  - [X] User registration and authentication
  - [X] JWT token-based authentication
  - [X] Password hashing with bcrypt
  - [X] Role-based access control
  - [X] Admin user creation
- [X] **Project Management**

  - [X] Project creation and management
  - [X] Project file upload to AWS S3
  - [X] Project metadata management
  - [X] Project listing and retrieval
- [X] **Capture Management**

  - [X] Insta360 file upload (.insp/.insv)
  - [X] Capture initialization workflow
  - [X] File validation and processing
  - [X] AWS S3 integration for file storage
- [X] **Floor Plan Management**

  - [X] Floor plan upload (PDF, JPEG, PNG)
  - [X] Image processing with Pillow
  - [X] PDF handling with PyMuPDF
  - [X] Floor plan CRUD operations
- [X] **File Storage & Processing**

  - [X] AWS S3 integration
  - [X] Multipart file uploads
  - [X] File type validation
  - [X] Secure file access URLs

### 🔄 In Progress

- [ ] **Advanced Analytics**

  - [ ] AI-powered project insights
  - [ ] Progress tracking algorithms
  - [ ] Delay prediction models
- [ ] **Real-time Monitoring**

  - [ ] Live construction progress tracking
  - [ ] Real-time notifications
  - [ ] WebSocket integration

### 📋 Planned Features

- [ ] **BIM Integration**

  - [ ] 3D model integration
  - [ ] BIM data synchronization
  - [ ] Model comparison tools
- [ ] **Computer Vision**

  - [ ] Automated progress detection
  - [ ] Quality control automation
  - [ ] Safety monitoring

## 🔒 Security Features

- **Authentication**: JWT-based secure authentication
- **Password Security**: bcrypt hashing with salt
- **Input Validation**: Pydantic models for data validation
- **File Security**: AWS S3 with secure access policies
- **CORS Protection**: Configurable CORS middleware
- **Role-based Access**: User role management system

## 🚀 Getting Started

1. **Quick Start**: Follow the installation steps above
2. **Create Admin User**: Use the default admin credentials or set your own in `.env`
3. **Upload Files**: Start by creating a project and uploading Insta360 captures
4. **API Testing**: Use the Swagger UI at `/docs` to test all endpoints
