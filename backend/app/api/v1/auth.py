from fastapi import APIRouter
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from starlette.concurrency import run_in_threadpool

from app.core.db import DB
from app.core.errors import APIError
from app.core.security import dummy_hash, issue_token, passwords
from app.models.content import User
from app.schemas.auth import Login, Register, Token, UserInfo

router = APIRouter(prefix="/auth", tags=["auth"])


def token_for(user):
    return Token(access_token=issue_token(user), user=UserInfo.model_validate(user, from_attributes=True))


@router.post("/register", response_model=Token, status_code=201)
async def register(payload: Register, db: DB):
    password_hash = await run_in_threadpool(passwords.hash, payload.password.get_secret_value())
    stmt = (
        insert(User)
        .values(
            email=str(payload.email).lower(), display_name=payload.display_name, password_hash=password_hash
        )
        .on_conflict_do_nothing(index_elements=[User.email])
    )
    user = await db.scalar(stmt.returning(User))
    if user is None:
        raise APIError(409, "VALIDATION_ERROR", "该邮箱已注册")
    return token_for(user)


@router.post("/login", response_model=Token)
async def login(payload: Login, db: DB):
    user = await db.scalar(select(User).where(User.email == str(payload.email).lower()))
    valid = await run_in_threadpool(
        passwords.verify, payload.password.get_secret_value(), user.password_hash if user else dummy_hash
    )
    if not valid or user is None or not user.is_active:
        raise APIError(401, "UNAUTHORIZED", "邮箱或密码有误")
    return token_for(user)
