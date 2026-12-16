"""FSM-хранилище aiogram поверх Redis.

Заменяет MemoryStorage: состояние диалога и данные переживают рестарт бота.
"""

from __future__ import annotations

import json
from contextlib import asynccontextmanager
from typing import Any, AsyncIterator

from aiogram.fsm.storage.base import BaseStorage, StateType, StorageKey
from redis.asyncio import Redis


class RedisStorage(BaseStorage):
    """Хранилище FSM (состояние + data) в Redis с TTL на ключ."""

    def __init__(self, redis: Redis, prefix: str = "fsm", ttl: int = 86400) -> None:
        self._redis = redis
        self._prefix = prefix
        self._ttl = ttl  # 24 часа — диалог "забывается", если его бросили

    # --- внутренние helpers -------------------------------------------------
    def _key(self, key: StorageKey) -> str:
        """Уникальный ключ: бот + чат + пользователь."""
        return f"{self._prefix}:{key.bot_id}:{key.chat_id}:{key.user_id}"

    async def _load(self, key: StorageKey) -> dict[str, Any]:
        raw = await self._redis.get(self._key(key))
        if not raw:
            return {}
        try:
            data = json.loads(raw)
            return data if isinstance(data, dict) else {}
        except ValueError:
            return {}

    async def _save(self, key: StorageKey, payload: dict[str, Any]) -> None:
        await self._redis.set(
            self._key(key),
            json.dumps(payload, ensure_ascii=False),
            ex=self._ttl,
        )

    # --- интерфейс BaseStorage ----------------------------------------------
    @staticmethod
    def _state_to_str(state: StateType | None) -> str | None:
        """Нормализует состояние: aiogram может передать и State, и str."""
        if state is None:
            return None
        if isinstance(state, str):
            return state
        return getattr(state, "state", None)

    async def set_state(self, key: StorageKey, state: StateType | None = None) -> None:
        data = await self._load(key)
        data["state"] = self._state_to_str(state)
        await self._save(key, data)

    async def get_state(self, key: StorageKey) -> str | None:
        data = await self._load(key)
        return data.get("state")

    async def set_data(self, key: StorageKey, data: dict[str, Any] | None = None) -> None:
        payload = await self._load(key)
        payload["data"] = data or {}
        await self._save(key, payload)

    async def get_data(self, key: StorageKey) -> dict[str, Any]:
        payload = await self._load(key)
        data = payload.get("data")
        return data if isinstance(data, dict) else {}

    async def update_data(self, key: StorageKey, data: dict[str, Any]) -> dict[str, Any]:
        current = await self.get_data(key)
        current.update(data)
        await self.set_data(key, current)
        return current

    @asynccontextmanager
    async def lock(self, key: StorageKey) -> AsyncIterator[None]:
        """Заглушка блокировки: операции с отдельным ключом и так атомарны."""
        yield

    async def close(self) -> None:
        """Ничего не закрываем — соединением владеет общий клиент Redis."""
        return None
