"""Сервис работы с пользователями: регистрация и обновление активности."""

from __future__ import annotations

import logging

from aiogram.types import User as TgUser
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from bot.db.base import utcnow
from bot.db.models import Subscription, User
from config import settings

log = logging.getLogger(__name__)


def _is_admin(tg_user: TgUser) -> bool:
    """Сравнивает Telegram ID с ADMIN_ID из .env."""
    return bool(settings.admin_id) and tg_user.id == settings.admin_id


async def get_or_create_user(
    session: AsyncSession, tg_user: TgUser, *, region: str | None = None
) -> User:
    """Возвращает пользователя, создавая профиль при первом контакте (ТЗ, п.1.2)."""
    user = await session.get(User, tg_user.id)

    if user is None:
        user = User(
            id=tg_user.id,
            username=tg_user.username,
            first_name=tg_user.first_name,
            region=region,
            is_admin=_is_admin(tg_user),
            created_at=utcnow(),
            last_active_at=utcnow(),
        )
        session.add(user)
        await session.flush()
        log.info("Зарегистрирован новый пользователь: %s (@%s)", tg_user.id, tg_user.username)
        return user

    # Обновляем профиль: username/имя могли измениться, активность — всегда
    changed = False
    if tg_user.username and user.username != tg_user.username:
        user.username = tg_user.username
        changed = True
    if tg_user.first_name and user.first_name != tg_user.first_name:
        user.first_name = tg_user.first_name
        changed = True
    if region and user.region != region:
        user.region = region
        changed = True
    user.last_active_at = utcnow()
    if not changed:
        await session.flush()

    return user


async def touch_user(session: AsyncSession, user_id: int) -> None:
    """Обновляет метку последней активности."""
    await session.execute(
        update(User)
        .where(User.id == user_id)
        .values(last_active_at=utcnow())
    )


async def get_user_card(
    session: AsyncSession, user_id: int
) -> tuple[User, list[Subscription]] | None:
    """Пользователь + его подписки (для админ-карточки)."""
    user = await session.get(User, user_id)
    if user is None:
        return None
    subs = list(
        (
            await session.execute(
                select(Subscription).where(Subscription.user_id == user_id)
            )
        )
        .scalars()
        .all()
    )
    return user, subs
