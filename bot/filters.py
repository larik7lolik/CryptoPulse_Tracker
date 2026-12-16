"""Пользовательские фильтры aiogram."""

from __future__ import annotations

from aiogram.filters import BaseFilter
from aiogram.types import Message


class NotCommandFilter(BaseFilter):
    """Пропускает только обычный текст (не начинается с "/").

    Нужен, чтобы сообщение-команда (например, /subscriptions) во время
    FSM-диалога не было "съедено" обработчиком состояния, а дошло
    до роутера с командой.
    """

    async def __call__(self, message: Message) -> bool:
        text = message.text or ""
        return bool(text) and not text.startswith("/")


# Готовый экземпляр для использования в декораторах
not_command = NotCommandFilter()
