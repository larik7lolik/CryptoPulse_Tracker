"""Онбординг: /start, главное меню, помощь, обработка блокировки бота."""

from __future__ import annotations

import logging

from aiogram import F, Router
from aiogram.filters import Command, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.types import (
    CallbackQuery,
    ChatMemberUpdated,
    Message,
)
from sqlalchemy import delete

from bot.db.models import User
from bot.db.session import SessionLocal
from bot.keyboards import main_menu_kb
from bot.services.users import get_or_create_user

log = logging.getLogger(__name__)
router = Router(name="common")

WELCOME_TEXT = (
    "👋 <b>CryptoPulse</b> — твой сторож за ценами криптовалют.\n\n"
    "Создавай <b>подписки</b> на монеты, задавай порог изменения в "
    "<b>%</b> и период проверки — бот сам следит за рынком и напишет, "
    "когда цена движется.\n\n"
    "📈 Рост — <b>зелёный</b>, падение — <b>красное</b>. Без лишнего шума: "
    "уведомление приходит только при достижении твоего порога."
)

HELP_TEXT = (
    "❓ <b>Как пользоваться CryptoPulse</b>\n\n"
    "<b>1.</b> ➕ Добавить подписку — выбери монету из Top-10 или введи тикер "
    "(BTC, ETH, SOL…).\n"
    "<b>2.</b> Задай <b>порог изменения</b> в % — например <code>0.05</code>.\n"
    "<b>3.</b> Выбери <b>период проверки</b>: 5 мин, 10 мин, 1 час, 1 день "
    "или введи свой в минутах.\n"
    "<b>4.</b> Подтверди — и бот начнёт следить за ценой.\n\n"
    "📊 <b>/subscriptions</b> — список подписок: порог, период, пауза, удаление\n"
    "🏆 <b>/achievements</b> — твои достижения\n"
    "❓ <b>/help</b> — эта справка\n\n"
    "⚙️ Лимит: до <b>10 активных подписок</b> на пользователя.\n"
    "Источник данных: <b>CoinGecko API</b>."
)


def _menu_text() -> str:
    return WELCOME_TEXT + "\n\n👇 Выбери действие:"


@router.message(CommandStart())
async def cmd_start(message: Message, state: FSMContext) -> None:
    """Регистрирует пользователя и показывает главное меню (ТЗ, модуль 1)."""
    await state.clear()  # выход из любого незавершённого диалога
    assert message.from_user is not None
    async with SessionLocal() as session:
        await get_or_create_user(session, message.from_user)
        await session.commit()

    await message.answer(_menu_text(), reply_markup=main_menu_kb())


@router.message(Command("help"))
async def cmd_help(message: Message, state: FSMContext) -> None:
    """Справка по командам."""
    await state.clear()
    await message.answer(HELP_TEXT, reply_markup=main_menu_kb())


@router.callback_query(F.data == "menu:main")
async def cb_main_menu(callback: CallbackQuery) -> None:
    """Возврат в главное меню (редактирует сообщение)."""
    await callback.answer()
    if callback.message is not None:
        await callback.message.edit_text(
            _menu_text(), reply_markup=main_menu_kb()
        )


@router.callback_query(F.data == "menu:help")
async def cb_help(callback: CallbackQuery) -> None:
    """Справка по кнопке меню."""
    await callback.answer()
    if callback.message is not None:
        await callback.message.edit_text(
            HELP_TEXT, reply_markup=main_menu_kb()
        )


@router.callback_query(F.data == "menu:subs")
async def cb_menu_subs(callback: CallbackQuery, state: FSMContext) -> None:
    """Показывает список подписок (модуль 4)."""
    from bot.handlers.subscriptions import show_subscriptions

    await show_subscriptions(callback, state)


# --- Блокировка бота пользователем (ТЗ, п.5 «удаляет аккаунт») -------------
@router.my_chat_member()
async def on_bot_chat_member(event: ChatMemberUpdated) -> None:
    """Удаляет профиль пользователя, если он вышел/заблокировал бота."""
    new_status = event.new_chat_member.status
    if not isinstance(new_status, str):
        new_status = getattr(new_status, "value", str(new_status))

    if new_status not in {"left", "kicked"}:
        return

    user_id = event.from_user.id if event.from_user else event.chat.id
    async with SessionLocal() as session:
        # Каскад в БД удалит подписки и достижения вместе с пользователем
        result = await session.execute(delete(User).where(User.id == user_id))
        await session.commit()
    if result.rowcount:
        log.info("Пользователь %s удалил/заблокировал бота — профиль удалён", user_id)


@router.message(F.content_type == "new_chat_members")
async def on_new_members(message: Message) -> None:
    """Бота добавили в группу — вежливо отвечаем (профиль не создаём)."""
    if message.from_user and message.from_user.is_bot:
        return
    await message.answer(
        "👋 Я <b>CryptoPulse</b>! Добавляй меня в личку: создам алерты "
        "по ценам криптовалют."
    )
