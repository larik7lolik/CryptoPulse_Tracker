"""Middleware: обновляет last_active_at пользователя при любой активности."""

from __future__ import annotations

from typing import Any, Awaitable, Callable

from aiogram import BaseMiddleware
from aiogram.types import CallbackQuery, Message

from bot.db.base import utcnow
from bot.db.session import SessionLocal
from bot.db.models import User


class LastActiveMiddleware(BaseMiddleware):
    """Проставляет метку последней активности (ТЗ, п.5.2 «последняя активность»).

    Запускается для сообщений и нажатий на inline-кнопки.
    """

    async def __call__(
        self,
        handler: Callable[[Any], Awaitable[Any]],
        event: Message | CallbackQuery,
        data: dict[str, Any],
    ) -> Any:
        user = event.from_user
        if user is not None and not user.is_bot:
            async with SessionLocal() as session:
                await session.execute(
                    User.__table__.update()
                    .where(User.id == user.id)
                    .values(last_active_at=utcnow())
                )
                await session.commit()
        return await handler(event, data)
