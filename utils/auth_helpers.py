from passlib.context import CryptContext
from fastapi import HTTPException, status, Depends
from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials
from sqlalchemy.orm import Session
from settings import settings

# Create password context using bcrypt
pwd_context = CryptContext(schemes=["bcrypt"], deprecated="auto")

# Create HTTP Bearer scheme for token authentication
security = HTTPBearer()

def hash_password(password: str) -> str:
    """
    Hash a password using bcrypt.
    
    Args:
        password: The plain text password to hash
        
    Returns:
        str: The hashed password
    """
    return pwd_context.hash(password)

def verify_password(plain_password: str, hashed_password: str) -> bool:
    """
    Verify a password against its hash.
    
    Args:
        plain_password: The plain text password to verify
        hashed_password: The hashed password to verify against
        
    Returns:
        bool: True if the password matches, False otherwise
    """
    return pwd_context.verify(plain_password, hashed_password)

def verify_token(token: str) -> bool:
    """
    Verify if the provided token matches the hardcoded admin token.
    
    Args:
        token: The token to verify
        
    Returns:
        bool: True if the token is valid, False otherwise
    """
    return token == settings.admin_token

async def get_current_user(credentials: HTTPAuthorizationCredentials = Depends(security)):
    """
    FastAPI dependency to get the current user from the authorization token.
    
    Args:
        credentials: The authorization credentials from the request header
        
    Returns:
        dict: User information if token is valid
        
    Raises:
        HTTPException: If token is invalid or missing
    """
    if not credentials:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authorization header is required",
            headers={"WWW-Authenticate": "Bearer"},
        )
    
    if not verify_token(credentials.credentials):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid authentication token",
            headers={"WWW-Authenticate": "Bearer"},
        )
    
    # Return admin user info since we're using hardcoded credentials
    return {
        "email": settings.admin_email,
        "is_admin": True,
        "authenticated": True
    } 