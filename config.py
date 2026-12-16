"""Глобальная конфигурация приложения CryptoPulse.

Все переменные окружения читаются из файла `.env` (через python-dotenv)
и приводятся к нужным типам один раз при импорте модуля.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

# Загружаем .env из корня проекта (независимо от текущей рабочие директории)
load_dotenv(Path(__file__).resolve().parent / ".env")


def _int(name: str, default: int) -> int:
    """Читает целочисленную переменную окружения с безопасным дефолтом."""
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    try:
        return int(raw.strip())
    except ValueError:
        return default


def _str(name: str, default: str) -> str:
    """Читает строковую переменную окружения с дефолтом."""
    raw = os.getenv(name)
    return raw.strip() if raw and raw.strip() else default


def _database_url(raw: str) -> str:
    """Приводит URL БД к asyncpg-схеме, если драйвер не указан.

    Провайдеры (Railway, Compose) отдают `postgresql://...`, а SQLAlchemy
    async-движку нужен `postgresql+asyncpg://`. Уже указанная схема
    (`+asyncpg`, `+psycopg`) не меняется.
    """
    if raw.startswith("postgresql://"):
        return "postgresql+asyncpg://" + raw[len("postgresql://") :]
    return raw


@dataclass(frozen=True, slots=True)
class Settings:
    """Неизменяемый снимок настроек приложения."""

    bot_token: str
    admin_id: int
    database_url: str
    redis_url: str
    coingecko_api_url: str
    price_cache_ttl: int
    check_job_seconds: int
    max_subscriptions: int
    timezone_offset_minutes: int
    log_level: str


settings = Settings(
    bot_token=_str("BOT_TOKEN", ""),
    admin_id=_int("ADMIN_ID", 0),
    database_url=_database_url(
        _str(
            "DATABASE_URL",
            "postgresql+asyncpg://postgres:postgres@localhost:5432/cryptopulse",
        )
    ),
    redis_url=_str("REDIS_URL", "redis://localhost:6379"),
    coingecko_api_url=_str(
        "COINGECKO_API_URL", "https://api.coingecko.com/api/v3"
    ),
    price_cache_ttl=_int("PRICE_CACHE_TTL", 30),
    check_job_seconds=_int("CHECK_JOB_SECONDS", 30),
    max_subscriptions=_int("MAX_SUBSCRIPTIONS", 10),
    timezone_offset_minutes=_int("TIMEZONE_OFFSET_MINUTES", 180),
    log_level=_str("LOG_LEVEL", "INFO").upper(),
)

if not settings.bot_token:  # ранняя и понятная диагностика
    raise RuntimeError(
        "BOT_TOKEN не задан. Скопируйте .env.example в .env и заполните его."
    )
