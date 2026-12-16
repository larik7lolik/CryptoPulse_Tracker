"""Клиент Redis: единое соединение для кэша, FSM и сессий."""

from __future__ import annotations

import logging
from typing import Any

import redis.asyncio as aioredis
from redis.asyncio import Redis

from config import settings

log = logging.getLogger(__name__)

# Единое соединение на процесс (создаётся в bot.main на старте)
redis: Redis | None = None


async def init_redis() -> Redis:
    """Создаёт и пингует подключение к Redis."""
    global redis
    redis = aioredis.from_url(
        settings.redis_url,
        encoding="utf-8",
        decode_responses=True,
        max_connections=10,
    )
    await redis.ping()
    log.info("Redis подключён: %s", settings.redis_url)
    return redis


async def close_redis() -> None:
    """Закрывает пул соединений Redis."""
    if redis is not None:
        await redis.aclose()
        log.info("Redis отключён")


def get_redis() -> Redis:
    """Возвращает активный клиент Redis (или кидает понятную ошибку)."""
    if redis is None:
        raise RuntimeError("Redis ещё не инициализирован — вызовите init_redis()")
    return redis


async def cache_get_json(key: str) -> Any | None:
    """Достаёт значение из Redis и декодирует JSON (None, если ключа нет)."""
    import json

    raw = await get_redis().get(key)
    if raw is None:
        return None
    try:
        return json.loads(raw)
    except ValueError:
        return None


async def cache_set_json(key: str, value: Any, ttl: int) -> None:
    """Сохраняет значение в Redis как JSON с TTL."""
    import json

    await get_redis().set(key, json.dumps(value, ensure_ascii=False), ex=ttl)
