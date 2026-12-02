"""Shared FastAPI dependencies: authentication (zollo_platform.auth) + role checks."""
from __future__ import annotations

from fastapi import Depends, HTTPException, status
from zollo_platform.auth import BearerAuth

from app.core.security import is_api_key
from app.db import get_db
from app.models.user import User
from app.services import user_service

auth = BearerAuth(
    get_db=get_db,
    resolve_token=user_service.resolve_token,
    is_api_key=is_api_key,
    description=(
        "A session token from POST /api/auth/login (or Google sign-in), "
        "or a personal API key (tabula_…)."
    ),
)

# The caller; 401 without a valid session token or API key.
get_current_user = auth.get_current_user
# The caller signed in with a session: API keys are refused, so a leaked key can't
# mint more keys, change the account's password or re-link its Google sign-in.
get_session_user = auth.get_session_user
# The caller if a valid bearer token was sent, else None.
get_optional_user = auth.get_optional_user


async def get_current_admin(user: User = Depends(get_current_user)) -> User:
    if not user.is_admin:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN, detail="Admin privileges required"
        )
    return user
