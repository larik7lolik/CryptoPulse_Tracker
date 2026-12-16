"""Модуль 4: просмотр, редактирование, пауза и удаление подписок."""

from __future__ import annotations

import logging
import uuid
from datetime import timedelta

from aiogram import F, Router
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.types import (
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
)
from sqlalchemy import delete, select

from bot.db.base import utcnow
from bot.db.models import Subscription
from bot.db.session import SessionLocal
from bot.filters import not_command
from bot.keyboards import (
    delete_confirm_kb,
    interval_kb,
    main_menu_kb,
    subscription_actions_kb,
    subscriptions_list_kb,
)
from bot.states import EditInterval, EditThreshold
from bot.utils import (
    format_date,
    format_price,
    format_threshold,
    html_escape,
    interval_label,
    parse_minutes,
    parse_threshold,
)

log = logging.getLogger(__name__)
router = Router(name="subscriptions")

NO_SUBS_TEXT = (
    "📊 <b>Мои подписки</b>\n\n"
    "Пока нет ни одной подписки. Добавь первую — и бот начнёт следить за ценой."
)
NOT_FOUND = "❌ Подписка не найдена или уже удалена."


def _card_text(sub: Subscription) -> str:
    """Карточка одной подписки (ТЗ, п.4.1)."""
    status = "✅ активна" if sub.is_active else "⏸ на паузе"
    return (
        f"📌 <b>{html_escape(sub.ticker)}</b> — {html_escape(sub.coin_name)}\n\n"
        f"Порог: <b>±{format_threshold(sub.threshold_percent)}%</b>\n"
        f"Период: <b>{interval_label(sub.check_interval_minutes)}</b>\n"
        f"Статус: <b>{status}</b>\n"
        f"Последняя цена: <code>{format_price(sub.last_price)}</code>\n"
        f"Создана: {format_date(sub.created_at)}"
    )


def _cancel_inline() -> InlineKeyboardMarkup:
    """Кнопка «Отмена» для диалогов редактирования."""
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="❌ Отмена", callback_data="subs:list")]
        ]
    )


def _empty_list_kb() -> InlineKeyboardMarkup:
    """Кнопки для пустого списка подписок."""
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="➕ Добавить подписку", callback_data="menu:add")],
            [InlineKeyboardButton(text="⬅️ В меню", callback_data="menu:main")],
        ]
    )


async def _list_payload(user_id: int) -> tuple[str, InlineKeyboardMarkup] | None:
    """Формирует текст и клавиатуру списка подписок (None — если подписок нет)."""
    async with SessionLocal() as session:
        subs = list(
            (
                await session.execute(
                    select(Subscription)
                    .where(Subscription.user_id == user_id)
                    .order_by(Subscription.created_at.asc())
                )
            )
            .scalars()
            .all()
        )

    if not subs:
        return None

    lines: list[str] = []
    for index, sub in enumerate(subs, start=1):
        status = "✅" if sub.is_active else "⏸"
        lines.append(
            f"{index}. {status} <b>{html_escape(sub.ticker)}</b> · "
            f"±{format_threshold(sub.threshold_percent)}% · "
            f"каждые {interval_label(sub.check_interval_minutes)}\n"
            f"    💰 <code>{format_price(sub.last_price)}</code>"
        )

    can_add = sum(1 for s in subs if s.is_active) < 10
    return (
        "📊 <b>Мои подписки</b>\n\n" + "\n".join(lines),
        subscriptions_list_kb(subs, can_add=can_add),
    )


async def show_subscriptions(
    callback: CallbackQuery, state: FSMContext | None = None
) -> None:
    """Список подписок — общий вход для /subscriptions, кнопки меню и «К списку»."""
    if state is not None:
        await state.clear()
    assert callback.from_user is not None

    payload = await _list_payload(callback.from_user.id)
    if payload is None:
        await callback.message.edit_text(NO_SUBS_TEXT, reply_markup=_empty_list_kb())
        return

    text, keyboard = payload
    await callback.message.edit_text(text, reply_markup=keyboard)


async def _load_own_subscription(
    callback: CallbackQuery, sub_id: str
) -> Subscription | None:
    """Загружает подписку и проверяет, что она принадлежит пользователю."""
    try:
        sub_uuid = uuid.UUID(sub_id)
    except (ValueError, AttributeError, TypeError):
        return None

    async with SessionLocal() as session:
        sub = await session.get(Subscription, sub_uuid)
        if sub is None or sub.user_id != callback.from_user.id:
            return None
        session.expunge(sub)  # отвязываем от закрываемой сессии
        return sub


async def _show_card(callback: CallbackQuery, sub: Subscription) -> None:
    """Отрисовывает карточку подписки с кнопками действий."""
    await callback.message.edit_text(
        _card_text(sub),
        reply_markup=subscription_actions_kb(str(sub.id), sub.is_active),
    )


async def _load_sub_for_message(
    message: Message, sub_id: str
) -> Subscription | None:
    """Аналог _load_own_subscription, но для текстовых сообщений."""
    try:
        sub_uuid = uuid.UUID(str(sub_id))
    except (ValueError, AttributeError, TypeError):
        return None

    async with SessionLocal() as session:
        sub = await session.get(Subscription, sub_uuid)
        if sub is None or message.from_user is None:
            return None
        if sub.user_id != message.from_user.id:
            return None
        session.expunge(sub)
        return sub


# --- список ----------------------------------------------------------------
@router.callback_query(F.data == "subs:list")
async def cb_list(callback: CallbackQuery, state: FSMContext) -> None:
    """Кнопка «К списку подписок»."""
    await show_subscriptions(callback, state)


@router.callback_query(F.data.startswith("subs:open:"))
async def cb_open(callback: CallbackQuery, state: FSMContext) -> None:
    """Открытие карточки подписки."""
    await state.clear()
    sub = await _load_own_subscription(callback, callback.data.split(":")[-1])
    if sub is None:
        await callback.answer(NOT_FOUND, show_alert=True)
        return
    await callback.answer()
    await _show_card(callback, sub)


# --- изменение порога ------------------------------------------------------
@router.callback_query(F.data.startswith("sub:thr:"))
async def cb_edit_threshold(callback: CallbackQuery, state: FSMContext) -> None:
    """Запрос нового порога (%)."""
    sub_id = callback.data.split(":")[-1]
    sub = await _load_own_subscription(callback, sub_id)
    if sub is None:
        await callback.answer(NOT_FOUND, show_alert=True)
        return

    await state.set_state(EditThreshold.value)
    await state.update_data(sub_id=sub_id)
    await callback.answer()
    await callback.message.edit_text(
        f"✏️ <b>Новый порог для {html_escape(sub.ticker)}</b>\n\n"
        "Введите процент изменения (например, <code>0.05</code>). "
        "Максимум 2 знака после запятой.",
        reply_markup=_cancel_inline(),
    )


@router.message(EditThreshold.value, F.text, not_command)
async def process_edit_threshold(message: Message, state: FSMContext) -> None:
    """Сохранение нового порога."""
    threshold = parse_threshold(message.text or "")
    if threshold is None:
        await message.answer(
            "❌ Некорректное значение. Пример: <code>0.05</code> "
            "(положительное, до 100, максимум 2 знака)."
        )
        return

    data = await state.get_data()
    sub = await _load_sub_for_message(message, str(data.get("sub_id", "")))
    if sub is None:
        await state.clear()
        await message.answer(NOT_FOUND, reply_markup=main_menu_kb())
        return

    async with SessionLocal() as session:
        db_sub = await session.get(Subscription, sub.id)
        if db_sub is not None:
            db_sub.threshold_percent = threshold
            await session.commit()

    sub.threshold_percent = threshold
    await state.clear()
    await message.answer(
        f"✅ Порог обновлён для <b>{html_escape(sub.ticker)}</b>: "
        f"<b>±{format_threshold(threshold)}%</b>",
        reply_markup=subscription_actions_kb(str(sub.id), sub.is_active),
    )


# --- изменение периода -----------------------------------------------------
@router.callback_query(F.data.startswith("sub:int:"))
async def cb_edit_interval(callback: CallbackQuery, state: FSMContext) -> None:
    """Кнопка «Изменить период» + выбор нового периода."""
    parts = callback.data.split(":")
    sub_id = parts[2]

    # "sub:int:<id>" -> показать кнопки; "sub:int:<id>:<minutes>" -> сохранить
    if len(parts) == 3:
        sub = await _load_own_subscription(callback, sub_id)
        if sub is None:
            await callback.answer(NOT_FOUND, show_alert=True)
            return
        await state.clear()
        await callback.answer()
        await callback.message.edit_text(
            f"⏱ <b>Период проверки {html_escape(sub.ticker)}</b>\n\n"
            f"Текущий: <b>{interval_label(sub.check_interval_minutes)}</b>. "
            "Выбери новый:",
            reply_markup=interval_kb(f"sub:int:{sub_id}"),
        )
        return

    raw = parts[3]
    if raw == "manual":
        sub = await _load_own_subscription(callback, sub_id)
        if sub is None:
            await callback.answer(NOT_FOUND, show_alert=True)
            return
        await state.set_state(EditInterval.value)
        await state.update_data(sub_id=sub_id)
        await callback.answer()
        await callback.message.edit_text(
            "✏️ Введи период в <b>минутах</b> "
            "(например: <code>30</code>, <code>2ч</code>, <code>1д</code>):",
            reply_markup=_cancel_inline(),
        )
        return

    minutes = parse_minutes(raw)
    if minutes is None:
        await callback.answer("Некорректный период", show_alert=True)
        return

    sub = await _load_own_subscription(callback, sub_id)
    if sub is None:
        await callback.answer(NOT_FOUND, show_alert=True)
        return

    async with SessionLocal() as session:
        db_sub = await session.get(Subscription, sub.id)
        if db_sub is not None:
            db_sub.check_interval_minutes = minutes
            db_sub.next_check_at = utcnow() + timedelta(minutes=minutes)
            await session.commit()

    sub.check_interval_minutes = minutes
    await callback.answer(f"Период: {interval_label(minutes)}")
    await _show_card(callback, sub)


@router.message(EditInterval.value, F.text, not_command)
async def process_edit_interval(message: Message, state: FSMContext) -> None:
    """Сохранение периода, введённого вручную."""
    minutes = parse_minutes(message.text or "")
    if minutes is None:
        await message.answer(
            "❌ Введите целое число от 1 до 43200 минут "
            "(можно <code>2ч</code>, <code>1д</code>)."
        )
        return

    data = await state.get_data()
    sub = await _load_sub_for_message(message, str(data.get("sub_id", "")))
    if sub is None:
        await state.clear()
        await message.answer(NOT_FOUND, reply_markup=main_menu_kb())
        return

    async with SessionLocal() as session:
        db_sub = await session.get(Subscription, sub.id)
        if db_sub is not None:
            db_sub.check_interval_minutes = minutes
            db_sub.next_check_at = utcnow() + timedelta(minutes=minutes)
            await session.commit()

    sub.check_interval_minutes = minutes
    await state.clear()
    await message.answer(
        f"✅ Период обновлён: <b>{interval_label(minutes)}</b> "
        f"для <b>{html_escape(sub.ticker)}</b>",
        reply_markup=subscription_actions_kb(str(sub.id), sub.is_active),
    )


# --- пауза / возобновление -------------------------------------------------
@router.callback_query(F.data.startswith("sub:pause:"))
async def cb_pause(callback: CallbackQuery) -> None:
    """Ставит подписку на паузу."""
    await _toggle_pause(callback, active=False)


@router.callback_query(F.data.startswith("sub:resume:"))
async def cb_resume(callback: CallbackQuery) -> None:
    """Возобновляет подписку."""
    await _toggle_pause(callback, active=True)


async def _toggle_pause(callback: CallbackQuery, *, active: bool) -> None:
    sub = await _load_own_subscription(callback, callback.data.split(":")[-1])
    if sub is None:
        await callback.answer(NOT_FOUND, show_alert=True)
        return

    async with SessionLocal() as session:
        db_sub = await session.get(Subscription, sub.id)
        if db_sub is not None:
            db_sub.is_active = active
            if active:
                db_sub.next_check_at = utcnow() + timedelta(
                    minutes=db_sub.check_interval_minutes
                )
            await session.commit()

    sub.is_active = active
    await callback.answer("⏸ На паузе" if not active else "▶️ Возобновлено")
    await _show_card(callback, sub)


# --- удаление --------------------------------------------------------------
@router.callback_query(F.data.startswith("sub:del:"))
async def cb_delete(callback: CallbackQuery) -> None:
    """Шаг подтверждения / фактическое удаление подписки."""
    parts = callback.data.split(":")
    sub_id = parts[2]
    confirm = len(parts) > 3 and parts[3] == "yes"

    sub = await _load_own_subscription(callback, sub_id)
    if sub is None:
        await callback.answer(NOT_FOUND, show_alert=True)
        return

    if not confirm:
        await callback.answer()
        await callback.message.edit_text(
            f"🗑 Удалить подписку <b>{html_escape(sub.ticker)}</b> "
            f"(±{format_threshold(sub.threshold_percent)}%)?",
            reply_markup=delete_confirm_kb(str(sub.id)),
        )
        return

    async with SessionLocal() as session:
        await session.execute(delete(Subscription).where(Subscription.id == sub.id))
        await session.commit()

    await callback.answer("🗑 Подписка удалена")
    await show_subscriptions(callback)


@router.message(Command("subscriptions"))
async def cmd_subscriptions(message: Message, state: FSMContext) -> None:
    """Команда /subscriptions — текстовый дубль кнопки «📊 Мои подписки»."""
    await state.clear()
    assert message.from_user is not None

    payload = await _list_payload(message.from_user.id)
    if payload is None:
        await message.answer(NO_SUBS_TEXT, reply_markup=_empty_list_kb())
        return

    text, keyboard = payload
    await message.answer(text, reply_markup=keyboard)
