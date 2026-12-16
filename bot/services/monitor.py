"""Движок мониторинга: проверка просроченных подписок и отправка алертов."""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta, timezone
from decimal import Decimal

from aiogram import Bot
from aiogram.exceptions import TelegramForbiddenError, TelegramRetryAfter
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from bot.db.base import utcnow
from bot.db.models import Subscription, User
from bot.db.session import SessionLocal
from bot.services import achievements
from bot.services.coingecko import coingecko
from bot.utils import format_dt, format_percent, format_price, html_escape

log = logging.getLogger(__name__)


def build_alert_keyboard(coin_id: str, ticker: str) -> InlineKeyboardMarkup:
    """Кнопка «Открыть график» под уведомлением."""
    url = f"https://www.coingecko.com/en/coins/{coin_id}"
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text=f"🔗 Открыть график {ticker}", url=url
                )
            ]
        ]
    )


async def _send_alert(
    bot: Bot,
    session: AsyncSession,
    sub: Subscription,
    price: Decimal,
    change: Decimal,
) -> bool:
    """Форматирует и отправляет уведомление. True — если сообщение ушло."""
    growing = change >= 0
    emoji = "📈 🟢" if growing else "📉 🔴"
    verb = "растёт!" if growing else "падает!"
    threshold = sub.threshold_percent

    text = (
        f"{emoji} <b>{html_escape(sub.ticker)} {verb}</b>\n\n"
        f"Текущая цена: <code>{format_price(price)}</code>\n"
        f"Изменение: <b>{format_percent(change)}</b> "
        f"(порог: {format_percent(threshold, with_sign=False)})\n"
        f"Время: {format_dt(utcnow())}"
    )

    try:
        await bot.send_message(
            chat_id=sub.user_id,
            text=text,
            reply_markup=build_alert_keyboard(sub.coin_id, sub.ticker),
        )
    except TelegramRetryAfter as exc:
        # Слишком часто шлём — ждём и пробуем ещё раз
        await asyncio.sleep(exc.retry_after)
        try:
            await bot.send_message(
                chat_id=sub.user_id,
                text=text,
                reply_markup=build_alert_keyboard(sub.coin_id, sub.ticker),
            )
        except Exception as retry_exc:  # noqa: BLE001
            log.warning("Алерт не доставлен (retry) user=%s: %s", sub.user_id, retry_exc)
            return False
    except TelegramForbiddenError:
        # Пользователь заблокировал бота — удаляем его профиль (ТЗ, п.5)
        log.info("Пользователь %s заблокировал бота — удаляю профиль", sub.user_id)
        await session.execute(delete(User).where(User.id == sub.user_id))
        await session.flush()
        return False
    except Exception as exc:  # noqa: BLE001
        log.warning("Не удалось отправить алерт user=%s: %s", sub.user_id, exc)
        return False

    return True


async def check_due_subscriptions(bot: Bot) -> None:
    """Основная задача планировщика: найти просроченные подписки и проверить цены."""
    now = datetime.now(timezone.utc)

    async with SessionLocal() as session:
        subs = list(
            (
                await session.execute(
                    select(Subscription).where(
                        Subscription.is_active.is_(True),
                        Subscription.next_check_at <= now,
                    )
                )
            )
            .scalars()
            .all()
        )
        if not subs:
            return

        log.debug("Проверяю подписок: %s", len(subs))

        try:
            prices = await coingecko.get_prices([s.coin_id for s in subs])
        except Exception as exc:  # noqa: BLE001
            log.warning("Ошибка получения цен: %s", exc)
            # Не срываем расписание — просто переносим проверку на следующий цикл
            for sub in subs:
                sub.next_check_at = now + timedelta(minutes=5)
            await session.commit()
            return

        for sub in subs:
            price = prices.get(sub.coin_id)
            previous = sub.last_price

            # Следующая проверка планируется в любом случае (даже без цены)
            sub.next_check_at = now + timedelta(
                minutes=sub.check_interval_minutes
            )

            if price is None:
                continue

            sub.last_price = price

            # Первая проверка: базовой ценой становится текущая
            if previous is None or previous == 0:
                continue

            change = (price - previous) / previous * Decimal("100")
            if abs(change) < sub.threshold_percent:
                continue

            delivered = await _send_alert(bot, session, sub, price, change)
            if delivered:
                # Геймификация: активность дня + первое уведомление
                await achievements.register_daily_activity(sub.user_id)
                if await achievements.unlock(
                    session,
                    sub.user_id,
                    "first_alert",
                    details=f"{sub.ticker}: {format_percent(change)}",
                ):
                    info = achievements.ACHIEVEMENT_BY_CODE["first_alert"]
                    await bot.send_message(
                        chat_id=sub.user_id,
                        text=(
                            f"🏆 Достижение разблокировано: "
                            f"{info.emoji} <b>{info.title}</b>\n"
                            f"<i>{info.description}</i>"
                        ),
                    )

        await session.commit()


async def force_check_subscription(
    bot: Bot, session: AsyncSession, sub: Subscription
) -> tuple[bool, Decimal | None]:
    """Проверяет одну подписку немедленно (используется при создании/редактировании).

    Возвращает (отправлен_ли_алерт, текущая_цена).
    """
    prices = await coingecko.get_prices([sub.coin_id])
    price = prices.get(sub.coin_id)
    if price is None:
        return False, None

    previous = sub.last_price
    sub.last_price = price
    sub.next_check_at = datetime.now(timezone.utc) + timedelta(
        minutes=sub.check_interval_minutes
    )

    if previous is None or previous == 0:
        return False, price

    change = (price - previous) / previous * Decimal("100")
    if abs(change) < sub.threshold_percent:
        return False, price

    delivered = await _send_alert(bot, session, sub, price, change)
    if delivered:
        await achievements.register_daily_activity(sub.user_id)
        await achievements.unlock(session, sub.user_id, "first_alert")
    return delivered, price
