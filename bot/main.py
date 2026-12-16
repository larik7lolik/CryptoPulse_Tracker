"""Точка входа CryptoPulse: сборка диспетчера и проверка подключений.

Long polling убран: бот больше не «висит» в ожидании сообщений.
Проверка цен и отправка алертов выполняются standalone-скриптом
check_prices.py по расписанию GitHub Actions (см. .github/workflows/cron.yml).

Здесь остаётся:
* build_dispatcher() — сборка диспетчера (используется dialog_test.py);
* main() — разовая проверка подключения к Redis/PostgreSQL, после которой
  процесс завершается (точка входа `python -m bot.main`).
"""

from __future__ import annotations

import asyncio
import logging
import sys

from aiogram import Dispatcher

from bot.db.base import Base
from bot.db.session import close_engine, engine
from bot.fsm import RedisStorage
from bot.handlers import achievements as achievements_handlers
from bot.handlers import admin as admin_handlers
from bot.handlers import common as common_handlers
from bot.handlers import create as create_handlers
from bot.handlers import subscriptions as subscriptions_handlers
from bot.middlewares import LastActiveMiddleware
from bot.services.redis_client import close_redis, get_redis, init_redis
from config import settings

log = logging.getLogger("cryptopulse")


def setup_logging() -> None:
    """Логирование в stdout (удобно для Docker)."""
    logging.basicConfig(
        level=getattr(logging, settings.log_level, logging.INFO),
        format="%(asctime)s | %(levelname)-8s | %(name)s | %(message)s",
        datefmt="%d.%m.%Y %H:%M:%S",
        stream=sys.stdout,
    )
    logging.getLogger("aiogram").setLevel(logging.INFO)
    logging.getLogger("aiohttp").setLevel(logging.WARNING)


async def create_tables() -> None:
    """Создаёт таблицы, если их ещё нет (для MVP без Alembic)."""
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    log.info("PostgreSQL: таблицы проверены/созданы")


def build_dispatcher() -> Dispatcher:
    """Собирает диспетчер: FSM в Redis, роутеры, middleware."""
    # FSM-состояния диалогов живут в Redis — переживают рестарты
    dp = Dispatcher(storage=RedisStorage(get_redis()))

    # Порядок важен: админка и онбординг — раньше FSM-диалогов
    dp.include_router(admin_handlers.router)
    dp.include_router(common_handlers.router)
    dp.include_router(create_handlers.router)
    dp.include_router(subscriptions_handlers.router)
    dp.include_router(achievements_handlers.router)

    # Метка последней активности для всех сообщений и нажатий кнопок
    dp.message.middleware(LastActiveMiddleware())
    dp.callback_query.middleware(LastActiveMiddleware())
    return dp


async def main() -> None:
    """Разовая проверка подключений; процесс завершается, polling не запускается."""
    setup_logging()

    # Redis и PostgreSQL пингуются при инициализации — сразу видно проблемы
    await init_redis()
    await create_tables()

    await close_redis()
    await close_engine()
    log.info(
        "CryptoPulse: подключения в порядке. "
        "Polling отключён — алерты отправляет check_prices.py (GitHub Actions)."
    )


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except (KeyboardInterrupt, SystemExit):
        print("Остановлено пользователем")
