"""Планировщик APScheduler: периодический запуск проверки цен."""

from __future__ import annotations

import logging

from aiogram import Bot
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.interval import IntervalTrigger

from config import settings
from bot.services.monitor import check_due_subscriptions

log = logging.getLogger(__name__)

# Один планировщик на процесс, запускается в bot.main
scheduler = AsyncIOScheduler(timezone="UTC")


def start_scheduler(bot: Bot) -> None:
    """Регистрирует cron-задачу мониторинга и запускает планировщик."""
    scheduler.add_job(
        check_due_subscriptions,
        trigger=IntervalTrigger(seconds=settings.check_job_seconds),
        args=(bot,),
        id="price_monitor",
        name="Проверка цен по подпискам",
        max_instances=1,  # не даём наложиться друг на друга
        coalesce=True,
        misfire_grace_time=60,
        replace_existing=True,
    )
    scheduler.start()
    log.info(
        "APScheduler запущен: интервал проверки %s сек", settings.check_job_seconds
    )


def stop_scheduler() -> None:
    """Останавливает планировщик (если запущен)."""
    if scheduler.running:
        scheduler.shutdown(wait=False)
        log.info("APScheduler остановлен")
