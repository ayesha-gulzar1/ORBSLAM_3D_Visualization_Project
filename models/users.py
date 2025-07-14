from pydantic import BaseModel, EmailStr, Field, ConfigDict
from datetime import datetime
from typing import Optional

class UserBase(BaseModel):
    """Base user model with common attributes"""
    email: EmailStr = Field(..., description="User's email address")

class UserResponse(UserBase):
    """Model for user responses from the API"""
    id: int
    registered_on: datetime

    class Config:
        from_attributes = True

class SigninResponse(BaseModel):
    """Schema for signin response with token"""
    access_token: str = Field(..., description="Authentication token")
    token_type: str = Field(default="bearer", description="Token type")
    user: UserResponse = Field(..., description="User information")

    model_config = ConfigDict(
        json_schema_extra={
            "example": {
                "access_token": "aibimz_admin_token_123456",
                "token_type": "bearer",
                "user": {
                    "id": 1,
                    "email": "admin123@gmail.com",
                    "registered_on": "2024-01-01T00:00:00Z"
                }
            }
        }
    )

class UserSignin(BaseModel):
    """Schema for user signin request"""
    email: EmailStr = Field(..., description="Email address")
    password: str = Field(..., description="User's password")

class UserUpdate(BaseModel):
    """Schema for user profile update request"""
    email: Optional[EmailStr] = Field(None, description="New email address")
    password: Optional[str] = Field(
        None,
        min_length=8,
        max_length=100,
        description="New password (min 8 characters)"
    )

    model_config = ConfigDict(from_attributes=True)

class UserResponse(UserBase):
    """Schema for user response (excludes password)"""
    id: int = Field(..., description="User's unique identifier")
    registered_on: datetime = Field(..., description="User registration timestamp")

    model_config = ConfigDict(
        from_attributes=True,
        json_schema_extra={
            "example": {
                "id": 1,
                "email": "user@example.com",
                "registered_on": "2024-01-01T00:00:00Z"
            }
        }
    )