import asyncio
import functools
import logging
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager

from sqlalchemy import event
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from claw.config import settings

logger = logging.getLogger(__name__)

engine = create_async_engine(
    settings.database_url,
    pool_size=1,
    max_overflow=0,
    echo=settings.log_level == "DEBUG",
)


@event.listens_for(engine.sync_engine, "connect")
def _set_sqlite_pragmas(dbapi_conn, _connection_record):
    cursor = dbapi_conn.cursor()
    cursor.execute("PRAGMA journal_mode=WAL")
    cursor.execute("PRAGMA busy_timeout=5000")
    cursor.execute("PRAGMA synchronous=NORMAL")
    cursor.execute("PRAGMA foreign_keys=ON")
    cursor.close()


SessionFactory = async_sessionmaker(engine, expire_on_commit=False)


@asynccontextmanager
async def get_session() -> AsyncGenerator[AsyncSession, None]:
    async with SessionFactory() as session:
        try:
            yield session
            await session.commit()
        except Exception:
            await session.rollback()
            raise


def retry_on_lock(attempts: int = 3, backoff_ms: int = 50):
    """Decorator: retry a coroutine on SQLite 'database is locked' errors."""

    def decorator(fn):
        @functools.wraps(fn)
        async def wrapper(*args, **kwargs):
            for attempt in range(attempts):
                try:
                    return await fn(*args, **kwargs)
                except Exception as exc:
                    if "database is locked" in str(exc).lower() and attempt < attempts - 1:
                        wait = backoff_ms * (2**attempt) / 1000
                        logger.warning(
                            "SQLite locked, retrying in %.2fs (attempt %d)", wait, attempt + 1
                        )
                        await asyncio.sleep(wait)
                    else:
                        raise

        return wrapper

    return decorator


async def create_all_tables():
    from claw.models import Base  # noqa: F401 — imports all mapped classes

    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
