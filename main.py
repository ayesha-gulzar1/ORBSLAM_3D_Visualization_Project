from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
# from api import users, projects, captures, floorplans, stitching, validation
from api import users, projects, captures, floorplans, stitching, slam,capture_viewer
from database import engine
import tables
from api.capture_viewer import router as capture_viewer_router

tables.Base.metadata.create_all(bind=engine)

# Create FastAPI app
app = FastAPI(
    debug=True,
    title="AiBimz API",
    description="API for AiBimZ - Your A to Z solution for AI-powered project monitoring",
    openapi_url="/api/openapi.json",
)

# CORS configuration
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Include all routers
app.include_router(users.router)
app.include_router(projects.router)
app.include_router(captures.router)
app.include_router(floorplans.router)
app.include_router(stitching.router)
app.include_router(slam.router)
# app.include_router(capture_viewer.router)
app.include_router(capture_viewer_router)

# app.include_router(validation.router)
