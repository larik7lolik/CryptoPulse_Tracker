"""Модуль 6: система достижений (/achievements)."""

from __future__ import annotations

import logging

from aiogram import F, Router
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message
from sqlalchemy import select

from bot.db.models import Achievement
from bot.db.session import SessionLocal
from bot.keyboards import main_menu_kb
from bot.services import achievements as ach

log = logging.getLogger(__name__)
router = Router(name="achievements")

HEADER = "🏆 <b>Достижения</b>\n"


def _format_row(info: ach.AchievementInfo, unlocked_at: str | None) -> str:
    """Строка достижения: разблокированное — 🏆, заблокированное — 🔒."""
    if unlocked_at:
        return (
            f"{info.emoji} 🏆 <b>{info.title}</b>\n"
            f"    <i>{info.description}</i>\n"
            f"    <code>Получено: {unlocked_at}</code>"
        )
    return f"{info.emoji} 🔒 <b>{info.title}</b>\n    <i>{info.description}</i>"


async def _achievements_text(user_id: int) -> str:
    """Собирает полный список достижений с датами разблокировки."""
    async with SessionLocal() as session:
        # Дополнительные проверки "под капотом": 30 дней использования
        granted = await ach.check_time_achievements(session, user_id)
        await session.commit()

        rows = await session.scalars(
            select(Achievement).where(Achievement.user_id == user_id)
        )
        unlocked = {row.achievement_type: row.unlocked_at for row in rows.all()}

    for info in granted:
        log.debug("Выдано при просмотре: %s", info.code)

    from bot.utils import format_dt

    lines = []
    for info in ach.ACHIEVEMENTS:
        at = unlocked.get(info.code)
        lines.append(_format_row(info, format_dt(at) if at else None))

    streak = await ach.streak_days(user_id)
    footer = (
        f"\n🔥 Текущая серия: <b>{streak}</b> дн. (нужно 7 подряд)"
    )
    return HEADER + "\n" + "\n\n".join(lines) + footer


@router.message(Command("achievements"))
async def cmd_achievements(message: Message, state: FSMContext) -> None:
    """Показывает список достижений пользователя."""
    await state.clear()
    assert message.from_user is not None
    text = await _achievements_text(message.from_user.id)
    await message.answer(text, reply_markup=main_menu_kb())


@router.callback_query(F.data == "menu:achievements")
async def cb_achievements(callback: CallbackQuery, state: FSMContext) -> None:
    """Достижения по кнопке."""
    await state.clear()
    assert callback.from_user is not None
    text = await _achievements_text(callback.from_user.id)
    await callback.answer()
    await callback.message.edit_text(text, reply_markup=main_menu_kb())
