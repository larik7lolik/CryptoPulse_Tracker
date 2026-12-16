"""Точка входа CryptoPulse: инициализация, роутеры, polling."""

from __future__ import annotations

import asyncio
import logging
import sys

from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.types import ErrorEvent

from bot.db.base import Base
from bot.db.session import close_engine, engine
from bot.fsm import RedisStorage
from bot.handlers import achievements as achievements_handlers
from bot.handlers import admin as admin_handlers
from bot.handlers import common as common_handlers
from bot.handlers import create as create_handlers
from bot.handlers import subscriptions as subscriptions_handlers
from bot.middlewares import LastActiveMiddleware
from bot.services.coingecko import coingecko
from bot.services.redis_client import close_redis, get_redis, init_redis
from bot.services.scheduler import start_scheduler, stop_scheduler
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
    logging.getLogger("apscheduler").setLevel(logging.WARNING)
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


async def on_startup(bot: Bot) -> None:
    """Стартовые задачи: HTTP-клиент, схема БД, планировщик."""
    await coingecko.startup()
    await create_tables()
    start_scheduler(bot)
    log.info("CryptoPulse запущен (ADMIN_ID=%s)", settings.admin_id)


async def on_shutdown() -> None:
    """Корректное закрытие всех ресурсов."""
    stop_scheduler()
    await coingecko.shutdown()
    await close_redis()
    await close_engine()
    log.info("Ресурсы освобождены, бот остановлен")


async def main() -> None:
    """Главная корутина: Redis -> бот -> long polling."""
    setup_logging()

    # 1. Redis нужен до диспетчера (FSM) и до планировщика (кэш цен)
    await init_redis()

    # 2. Telegram-клиент и диспетчер
    bot = Bot(
        token=settings.bot_token,
        default=DefaultBotProperties(parse_mode=ParseMode.HTML),
    )
    dp = build_dispatcher()

    @dp.error()
    async def on_error(event: ErrorEvent) -> bool:
        """Централизованная обработка ошибок обработчиков."""
        log.exception(
            "Ошибка обработки апдейта: %s", event.exception, exc_info=event.exception
        )
        return True  # ошибки не роняют polling

    # 3. HTTP-клиент CoinGecko, схема БД, APScheduler
    await on_startup(bot)

    try:
        await dp.start_polling(bot, allowed_updates=dp.resolve_used_update_types())
    finally:
        await on_shutdown()
        await bot.session.close()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except (KeyboardInterrupt, SystemExit):
        print("Остановлено пользователем")
