from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from typing import List
from sqlalchemy import or_

from database import get_db
from tables import User
from models.users import UserSignin, UserUpdate, UserResponse, SigninResponse
from utils.logger import logger
from utils.auth_helpers import verify_password, hash_password, get_current_user
from settings import settings

router = APIRouter(
    prefix="/api/users",
    tags=["Users"]
)

@router.post("/signin", response_model=SigninResponse)
async def signin(user_data: UserSignin, db: Session = Depends(get_db)):
    """
    Authenticate using fixed credentials and return access token.
    
    """
    try:
        logger.info(f"Attempting signin with provided credentials")
        
        # Check if credentials match the fixed admin credentials
        if user_data.email != settings.admin_email or user_data.password != settings.admin_password:
            logger.warning("Failed login attempt - invalid credentials")
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid credentials"
            )
        
        # Get or create the admin user in the database
        user = db.query(User).filter(User.email == settings.admin_email).first()
        if not user:
            # Create admin user if it doesn't exist
            user = User(
                email=settings.admin_email,
                password=settings.admin_password
            )
            db.add(user)
            db.commit()
            db.refresh(user)
            logger.info("Admin user created in database")
        
        logger.info("User authenticated successfully")
        
        # Return token response
        return SigninResponse(
            access_token=settings.admin_token,
            token_type="bearer",
            user=user
        )
    except HTTPException:
        raise
    except SQLAlchemyError as e:
        logger.error(f"Database error during signin: {str(e)}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="An error occurred during authentication"
        )

@router.get("/me", response_model=UserResponse)
async def get_current_user_profile(
    current_user: dict = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """Get current user profile"""
    try:
        logger.info(f"Retrieving user profile: {current_user['email']}")
        user = db.query(User).filter(User.email == current_user['email']).first()
        if not user:
            logger.warning(f"User profile not found: {current_user['email']}")
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="User not found"
            )
        logger.info(f"Retrieved user profile successfully: {current_user['email']}")
        return user
    except SQLAlchemyError as e:
        logger.error(f"Database error while retrieving user profile {current_user['email']}: {str(e)}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="An error occurred while retrieving the user profile"
        )

@router.put("/me", response_model=UserResponse)
async def update_user_profile(
    user_update: UserUpdate,
    current_user: dict = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """Update current user profile"""
    try:
        logger.info(f"Updating user profile: {current_user['email']}")
        db_user = db.query(User).filter(User.email == current_user['email']).first()
        if not db_user:
            logger.warning(f"User profile not found for update: {current_user['email']}")
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="User not found"
            )
        
        # Check if email is being changed and if it's already taken
        if user_update.email and user_update.email != db_user.email:
            existing_user = db.query(User).filter(User.email == user_update.email).first()
            if existing_user:
                logger.warning(f"Email already taken during profile update: {user_update.email}")
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="Email already registered"
                )
            db_user.email = user_update.email
        
        # Update password if provided
        if user_update.password:
            db_user.password = hash_password(user_update.password)
        
        db.commit()
        db.refresh(db_user)
        logger.info(f"User profile updated successfully: {current_user['email']}")
        return db_user
    except HTTPException:
        raise
    except SQLAlchemyError as e:
        db.rollback()
        logger.error(f"Database error while updating user profile {current_user['email']}: {str(e)}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="An error occurred while updating the user profile"
        )

@router.delete("/me", status_code=status.HTTP_204_NO_CONTENT)
async def delete_user_profile(
    current_user: dict = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """Delete current user profile"""
    try:
        logger.info(f"Deleting user profile: {current_user['email']}")
        user = db.query(User).filter(User.email == current_user['email']).first()
        if not user:
            logger.warning(f"User profile not found for deletion: {current_user['email']}")
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="User not found"
            )
        
        db.delete(user)
        db.commit()
        logger.info(f"User profile deleted successfully: {current_user['email']}")
        return None
    except SQLAlchemyError as e:
        db.rollback()
        logger.error(f"Database error while deleting user profile {current_user['email']}: {str(e)}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="An error occurred while deleting the user profile"
        )
