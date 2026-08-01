import asyncio
import os
from contextlib import asynccontextmanager
from typing import AsyncGenerator
from sqlalchemy import event
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from app.config import settings
from app.db.base import Base
from app.db.models import ReviewJob


def ensure_db_dir(database_url: str) -> None:
    if "sqlite" in database_url and "///" in database_url:
        path_part = database_url.split("///")[-1]
        if path_part and path_part != ":memory:":
            dir_path = os.path.dirname(os.path.abspath(path_part))
            if dir_path:
                os.makedirs(dir_path, exist_ok=True)


def create_engine_and_session(database_url: str) -> tuple[AsyncEngine, async_sessionmaker[AsyncSession]]:
    ensure_db_dir(database_url)
    engine = create_async_engine(
        database_url,
        echo=False,
        future=True,
    )


    @event.listens_for(engine.sync_engine, "connect")
    def set_sqlite_pragma(dbapi_connection, connection_record):
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA journal_mode=WAL;")
        cursor.execute(f"PRAGMA busy_timeout={settings.sqlite_busy_timeout};")
        cursor.execute("PRAGMA foreign_keys=ON;")
        cursor.close()

    session_maker = async_sessionmaker(
        engine,
        class_=AsyncSession,
        expire_on_commit=False,
        autoflush=False,
    )
    return engine, session_maker


engine, AsyncSessionLocal = create_engine_and_session(settings.database_url)

# Module-level shared write lock for single-writer serialization
db_write_lock = asyncio.Lock()


@asynccontextmanager
async def serialized_write(session_factory: async_sessionmaker[AsyncSession] = AsyncSessionLocal) -> AsyncGenerator[AsyncSession, None]:
    """
    Async context manager that acquires the single application db_write_lock
    and yields an active session inside an auto-committed transaction block.
    """
    async with db_write_lock:
        async with session_factory() as session:
            async with session.begin():
                yield session


def _migrate_sqlite_schema(sync_conn) -> None:
    table_name = ReviewJob.__tablename__
    res = sync_conn.exec_driver_sql(f"PRAGMA table_info('{table_name}')").fetchall()
    if res:
        column_names = [row[1] for row in res]
        if "diff_text" not in column_names:
            sync_conn.exec_driver_sql(
                f"ALTER TABLE {table_name} ADD COLUMN diff_text TEXT NOT NULL DEFAULT ''"
            )


async def init_db(target_engine: AsyncEngine = engine) -> None:
    """Initialize database tables. Ensures directories exist for file-backed SQLite databases."""
    db_url_str = str(target_engine.url)
    if "sqlite" in db_url_str and "///" in db_url_str:
        file_path = db_url_str.split("///")[-1]
        if file_path and file_path != ":memory:":
            dir_path = os.path.dirname(os.path.abspath(file_path))
            if dir_path:
                os.makedirs(dir_path, exist_ok=True)

    async with target_engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
        if conn.dialect.name == "sqlite":
            await conn.run_sync(_migrate_sqlite_schema)


async def close_db(target_engine: AsyncEngine = engine) -> None:
    """Cleanly dispose database engine connections."""
    await target_engine.dispose()
