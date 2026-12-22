from datetime import UTC, datetime, timedelta
from typing import Annotated

import jwt
from fastapi import Depends
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pwdlib import PasswordHash
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.db import DB, get_engine
from app.core.errors import APIError
from app.models.content import User

passwords = PasswordHash.recommended()
dummy_hash = passwords.hash("unused-login-timing")
Bearer = Annotated[HTTPAuthorizationCredentials | None, Depends(HTTPBearer(auto_error=False))]


def issue_token(user: User) -> str:
    return jwt.encode(
        {"sub": user.public_id, "exp": datetime.now(UTC) + timedelta(hours=1)},
        get_settings().jwt_secret.get_secret_value(),
        algorithm="HS256",
    )


async def current_user(db: DB, auth: Bearer):
    denied = APIError(401, "UNAUTHORIZED", "请重新登录")
    if auth is None:
        raise denied
    try:
        payload = jwt.decode(
            auth.credentials,
            get_settings().jwt_secret.get_secret_value(),
            algorithms=["HS256"],
            options={"require": ["exp", "sub"]},
        )
    except jwt.InvalidTokenError as exc:
        raise denied from exc
    user = await db.scalar(select(User).where(User.public_id == payload["sub"], User.is_active))
    if user is None:
        raise denied
    return user


Actor = Annotated[User, Depends(current_user)]


async def authenticated_user_id(auth: Bearer) -> int:
    async with AsyncSession(get_engine()) as session:
        user = await current_user(session, auth)
        return user.id


AuthenticatedUserId = Annotated[int, Depends(authenticated_user_id)]
