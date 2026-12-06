"""Explicit environment URL, with async PostgreSQL/SQLite migrations."""

import asyncio
import os
from logging.config import fileConfig

from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool

from alembic import context
from app.repositories.models import Base

config = context.config
if config.config_file_name:
    fileConfig(config.config_file_name)
url = make_url(os.environ.get("DATABASE_URL") or config.get_main_option("sqlalchemy.url"))
if url.drivername == "sqlite":
    url = url.set(drivername="sqlite+aiosqlite")
elif url.drivername in {"postgres", "postgresql"}:
    url = url.set(drivername="postgresql+asyncpg")


def migrate(connection):
    context.configure(connection=connection, target_metadata=Base.metadata)
    with context.begin_transaction():
        context.run_migrations()


async def online():
    engine = create_async_engine(url, poolclass=NullPool)
    try:
        async with engine.connect() as connection:
            await connection.run_sync(migrate)
    finally:
        await engine.dispose()


if context.is_offline_mode():
    context.configure(url=url, target_metadata=Base.metadata, literal_binds=True)
    with context.begin_transaction():
        context.run_migrations()
else:
    asyncio.run(online())
