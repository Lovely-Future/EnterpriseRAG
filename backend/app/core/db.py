import asyncio
import sys
from collections.abc import AsyncIterator
from functools import lru_cache
from typing import Annotated

from fastapi import Depends
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from app.core.config import get_settings


def configure_event_loop():
    if sys.platform == "win32":
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())


def psycopg_url(value: str):
    url = make_url(value)
    if url.get_backend_name() != "postgresql":
        raise ValueError("DATABASE_URL must point to PostgreSQL")
    return url.set(drivername="postgresql+psycopg")


@lru_cache
def get_engine():
    return create_async_engine(psycopg_url(get_settings().database_url), pool_pre_ping=True)


async def get_session() -> AsyncIterator[AsyncSession]:
    async with AsyncSession(get_engine(), expire_on_commit=False) as session:
        try:
            async with session.begin():
                yield session
        except BaseException:
            for path in session.info.get("uncommitted_files", []):
                path.unlink(missing_ok=True)
            raise


DB = Annotated[AsyncSession, Depends(get_session, scope="function")]
