import asyncio
import os

from dotenv import dotenv_values
from sqlalchemy.ext.asyncio import create_async_engine

from alembic import context
from app.core.config import BACKEND
from app.core.db import configure_event_loop, psycopg_url

url = psycopg_url(os.environ.get("DATABASE_URL") or dotenv_values(BACKEND / ".env")["DATABASE_URL"])


def migrate(connection):
    context.configure(connection=connection, version_table_schema=connection.dialect.default_schema_name)
    with context.begin_transaction():
        context.run_migrations()


async def online():
    engine = create_async_engine(url)
    try:
        async with engine.connect() as connection:
            await connection.run_sync(migrate)
    finally:
        await engine.dispose()


if context.is_offline_mode():
    context.configure(url=url, literal_binds=True)
    with context.begin_transaction():
        context.run_migrations()
else:
    configure_event_loop()
    asyncio.run(online())
