"""Модуль 5: админ-панель (/admin, /users, /delete_user, карточка по форварду)."""

from __future__ import annotations

import logging
from datetime import timedelta

from aiogram import F, Router
from aiogram.filters import Command
from aiogram.types import Message
from sqlalchemy import delete, func, select

from bot.db.base import utcnow
from bot.db.models import Subscription, User
from bot.db.session import SessionLocal
from bot.utils import format_date, format_dt, format_threshold, html_escape, interval_label
from config import settings

log = logging.getLogger(__name__)
router = Router(name="admin")

HELP_ADMIN = (
    "🛡 <b>Админ-панель CryptoPulse</b>\n\n"
    "<code>/admin</code> — общая статистика\n"
    "<code>/users</code> — список пользователей\n"
    "<code>/delete_user &lt;id&gt;</code> — удалить пользователя\n"
    "или <b>перешли сообщение</b> пользователя — покажу его карточку."
)


def _is_admin(message: Message) -> bool:
    """Проверка доступа по ADMIN_ID из .env."""
    return bool(
        message.from_user and message.from_user.id == settings.admin_id
    )


def _tz_label() -> str:
    """Человекочитаемая метка пояса из TIMEZONE_OFFSET_MINUTES: 180 -> 'UTC+3'."""
    offset = settings.timezone_offset_minutes
    sign = "+" if offset >= 0 else "-"
    hours, minutes = divmod(abs(offset), 60)
    label = f"UTC{sign}{hours}"
    if minutes:
        label += f":{minutes:02d}"
    return label


@router.message(Command("admin"))
async def cmd_admin(message: Message) -> None:
    """Общая статистика бота (только для администратора)."""
    if not _is_admin(message):
        await message.answer("⛔ Команда доступна только администратору.")
        return

    now = utcnow()
    day_ago = now - timedelta(hours=24)
    week_ago = now - timedelta(days=7)
    month_ago = now - timedelta(days=30)

    async with SessionLocal() as session:
        total_users = await session.scalar(select(func.count()).select_from(User))
        active_24h = await session.scalar(
            select(func.count()).select_from(User).where(User.last_active_at >= day_ago)
        )
        active_7d = await session.scalar(
            select(func.count()).select_from(User).where(User.last_active_at >= week_ago)
        )
        active_30d = await session.scalar(
            select(func.count()).select_from(User).where(User.last_active_at >= month_ago)
        )
        total_subs = await session.scalar(
            select(func.count()).select_from(Subscription)
        )
        active_subs = await session.scalar(
            select(func.count())
            .select_from(Subscription)
            .where(Subscription.is_active.is_(True))
        )

    text = (
        "🛡 <b>CryptoPulse — статистика</b>\n\n"
        f"Пользователей всего: <code>{total_users or 0}</code>\n"
        f"Активные за 24ч: <code>{active_24h or 0}</code>\n"
        f"Активные за 7д: <code>{active_7d or 0}</code>\n"
        f"Активные за 30д: <code>{active_30d or 0}</code>\n\n"
        f"Подписок всего: <code>{total_subs or 0}</code>\n"
        f"Активных подписок: <code>{active_subs or 0}</code>\n\n"
        f"Время сервера ({_tz_label()}): <code>{format_dt(now)}</code>\n\n"
        + HELP_ADMIN
    )
    await message.answer(text)


@router.message(Command("users"))
async def cmd_users(message: Message) -> None:
    """Список последних пользователей (только для администратора)."""
    if not _is_admin(message):
        await message.answer("⛔ Команда доступна только администратору.")
        return

    async with SessionLocal() as session:
        rows = (
            await session.execute(
                select(User)
                .order_by(User.last_active_at.desc())
                .limit(30)
            )
        ).scalars().all()

        lines: list[str] = []
        for user in rows:
            subs_count = await session.scalar(
                select(func.count())
                .select_from(Subscription)
                .where(Subscription.user_id == user.id)
            )
            username = f"@{user.username}" if user.username else "—"
            lines.append(
                f"• <code>{user.id}</code> {html_escape(username)} "
                f"({html_escape(user.first_name or '—')}) — "
                f"подписок: {subs_count or 0}, "
                f"активен: {format_dt(user.last_active_at)}"
            )

    if not lines:
        await message.answer("Пользователей пока нет.")
        return

    await message.answer(
        "👥 <b>Пользователи</b> (последние 30):\n\n" + "\n".join(lines)
    )


@router.message(Command("delete_user"))
async def cmd_delete_user(message: Message) -> None:
    """Удаляет пользователя по ID: /delete_user 123456789."""
    if not _is_admin(message):
        await message.answer("⛔ Команда доступна только администратору.")
        return

    parts = (message.text or "").split()
    if len(parts) < 2 or not parts[1].isdigit():
        await message.answer(
            "Использование: <code>/delete_user 123456789</code>"
        )
        return

    target_id = int(parts[1])
    async with SessionLocal() as session:
        user = await session.get(User, target_id)
        if user is None:
            await message.answer(f"Пользователь <code>{target_id}</code> не найден.")
            return
        await session.execute(delete(User).where(User.id == target_id))
        await session.commit()

    log.info("Админ удалил пользователя %s", target_id)
    await message.answer(
        f"🗑 Пользователь <code>{target_id}</code> удалён вместе с подписками."
    )


def _forwarded_user_id(message: Message) -> int | None:
    """Достаёт ID автора пересланного сообщения (ТЗ, п.5.1)."""
    origin = getattr(message, "forward_origin", None)
    if origin is not None:
        # MessageOriginUser: автор — объект User
        sender = getattr(origin, "sender_user", None)
        sender_id = getattr(sender, "id", None)
        if isinstance(sender_id, int):
            return sender_id

        # Резерв: некоторые типы источников хранят ID напрямую
        direct_id = getattr(origin, "sender_user_id", None)
        if isinstance(direct_id, int):
            return direct_id

        # Пересылка из канала/группы: автора нет — берём chat источника
        source_chat = getattr(origin, "chat", None)
        chat_id = getattr(source_chat, "id", None)
        if isinstance(chat_id, int):
            return chat_id

    # Резервный вариант (на случай устаревшего API)
    legacy = getattr(message, "forward_from", None)
    legacy_id = getattr(legacy, "id", None)
    if isinstance(legacy_id, int):
        return legacy_id
    return None


@router.message(F.forward_origin)
async def on_forwarded_message(message: Message) -> None:
    """Форвард от админа -> карточка пользователя (ТЗ, п.5.1)."""
    if not _is_admin(message):
        return

    target_id = _forwarded_user_id(message)
    if target_id is None:
        await message.answer("Не удалось определить автора пересланного сообщения.")
        return

    async with SessionLocal() as session:
        user = await session.get(User, target_id)
        if user is None:
            await message.answer(
                f"Пользователь <code>{target_id}</code> не найден в базе.\n"
                "Возможно, он ещё не запускал бота."
            )
            return

        subs = list(
            (
                await session.execute(
                    select(Subscription).where(Subscription.user_id == target_id)
                )
            )
            .scalars()
            .all()
        )

    username = f"@{user.username}" if user.username else "—"
    region = user.region or "—"
    subs_lines = []
    for sub in subs:
        status = "✅" if sub.is_active else "⏸"
        subs_lines.append(
            f"{status} <b>{html_escape(sub.ticker)}</b> — "
            f"±{format_threshold(sub.threshold_percent)}%, "
            f"{interval_label(sub.check_interval_minutes)}, "
            f"создана {format_date(sub.created_at)}"
        )
    if not subs_lines:
        subs_lines = ["— подписок нет —"]

    text = (
        f"👤 <b>Карточка пользователя</b>\n\n"
        f"Telegram ID: <code>{user.id}</code>\n"
        f"Username: {html_escape(username)}\n"
        f"Имя: {html_escape(user.first_name or '—')}\n"
        f"Регион: {html_escape(region)}\n"
        f"Дата регистрации: {format_date(user.created_at)}\n"
        f"Последняя активность: {format_dt(user.last_active_at)}\n"
        f"Активных подписок: "
        f"<code>{sum(1 for s in subs if s.is_active)}</code>\n\n"
        "<b>Подписки:</b>\n" + "\n".join(subs_lines)
    )
    await message.answer(text)
