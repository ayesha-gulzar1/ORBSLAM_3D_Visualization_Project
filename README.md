# AiBimZ

AiBimZ is a cutting-edge platform that revolutionizes construction project monitoring by seamlessly integrating AI, BIM (Building Information Modeling), and real-time data analytics. Our platform provides end-to-end solutions for construction intelligence, enabling smarter decision-making and enhanced project outcomes.

## 🚀 Features

- **Real-time Project Monitoring**: Advanced computer vision and SLAM integration for live construction progress tracking
- **Intelligent Analytics**: AI-powered insights for project status, delays, and resource optimization
- **BIM Integration**: Seamless connection between physical construction and digital models
- **User Management**: Secure role-based access control for project stakeholders
- **Progress Visualization**: Interactive dashboards and reports for project visibility

## 🛠️ Technical Stack

- **Backend**: FastAPI (Python)
- **Database**: PostgreSQL
- **Authentication**: JWT-based secure authentication
- **Documentation**: OpenAPI (Swagger UI)
- **Dependencies**: See requirements.txt

## 📋 Prerequisites

- Python 3.8+
- PostgreSQL
- Virtual environment (recommended)

## 🔧 Installation

1. Clone the repository:

   ```bash
   git clone https://github.com/yourusername/aibimz.git
   cd aibimz
   ```
2. Create and activate virtual environment:

   ```bash
   python -m venv venv
   source venv/bin/activate  # On Windows: venv\Scripts\activate
   ```
3. Install dependencies:

   ```bash
   pip install -r requirements.txt
   ```
4. Set up environment variables:

   ```bash
   # Create .env file with the following variables
   DATABASE_URL=postgresql://user:password@localhost:5432/aibimz
   SECRET_KEY=your-secret-key
   ```
5. Run database migrations:

   ```bash
   alembic upgrade head
   ```
6. Start the server:

   ```bash
   uvicorn main:app --reload --host 0.0.0.0 --port 8000
   ```

## 🌐 API Documentation

Once the server is running, access the API documentation at:

- Swagger UI: `http://localhost:8000/docs`
- ReDoc: `http://localhost:8000/redoc`

## 📊 Project Structure

```
aibimz/
├── alembic/            # Database migrations
├── api/                # API endpoints
├── models/             # Data models
├── utils/              # Utility functions
├── logs/              # Application logs
├── main.py            # Application entry point
├── database.py        # Database configuration
├── settings.py        # Application settings
└── requirements.txt   # Project dependencies
```

## 🎯 Milestone 1: Core Infrastructure Setup

- [X] Basic project structure setup
- [X] Database integration with PostgreSQL
- [X] User management system
- [X] API endpoint structure
- [ ] SLAM integration preparation
- [ ] Basic computer vision pipeline
- [ ] Initial BIM connectivity

## 🔒 Security

- Secure password hashing using bcrypt
- JWT-based authentication
- Input validation and sanitization
- Role-based access control

## 🤝 Contributing

1. Fork the repository
2. Create your feature branch (`git checkout -b feature/AmazingFeature`)
3. Commit your changes (`git commit -m 'Add some AmazingFeature'`)
4. Push to the branch (`git push origin feature/AmazingFeature`)
5. Open a Pull Request
