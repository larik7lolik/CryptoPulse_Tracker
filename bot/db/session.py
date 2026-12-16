"""Асинхронный engine и фабрика сессий SQLAlchemy."""

from __future__ import annotations

from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from config import settings

# Engine создаётся один раз на процесс
engine: AsyncEngine = create_async_engine(
    settings.database_url,
    echo=False,
    pool_pre_ping=True,
    pool_size=5,
    max_overflow=10,
)

# Фабрика сессий: одна сессия = один запрос/транзакция
SessionLocal = async_sessionmaker(
    bind=engine,
    class_=AsyncSession,
    expire_on_commit=False,
    autoflush=False,
)


async def close_engine() -> None:
    """Корректно закрывает пул соединений при остановке бота."""
    await engine.dispose()
