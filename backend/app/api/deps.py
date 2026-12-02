"""Shared FastAPI dependencies: authentication (zollo_platform.auth) + role checks."""
from __future__ import annotations

from fastapi import Depends, HTTPException, status
from zollo_platform.auth import BearerAuth

from app.db import get_db
from app.models.user import User
from app.services import user_service

auth = BearerAuth(
    get_db=get_db,
    resolve_token=user_service.resolve_token,
    # Tabula has no API keys: every bearer token is a session.
    is_api_key=lambda _token: False,
    description="A session token from POST /api/auth/login (or Google sign-in).",
)

# The caller; 401 without a valid session token.
get_current_user = auth.get_current_user
# The caller if a valid bearer token was sent, else None.
get_optional_user = auth.get_optional_user


async def get_current_admin(user: User = Depends(get_current_user)) -> User:
    if not user.is_admin:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN, detail="Admin privileges required"
        )
    return user
