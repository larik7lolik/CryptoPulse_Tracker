"""Модуль 2: пошаговое создание подписки через FSM (ТЗ, п.2.1–2.4)."""

from __future__ import annotations

import logging
from datetime import timedelta
from decimal import Decimal

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message
from sqlalchemy import func, select

from bot.db.base import utcnow
from bot.db.models import Subscription
from bot.db.session import SessionLocal
from bot.filters import not_command
from bot.keyboards import (
    confirm_kb,
    interval_kb,
    main_menu_kb,
    top_coins_kb,
)
from bot.services import achievements
from bot.services.coingecko import CoinInfo, coingecko
from bot.services.monitor import force_check_subscription
from bot.services.users import get_or_create_user
from bot.states import CreateSubscription
from bot.utils import (
    format_price,
    format_threshold,
    html_escape,
    interval_label,
    parse_minutes,
    parse_threshold,
)
from config import settings

log = logging.getLogger(__name__)
router = Router(name="create")

ASK_TICKER = (
    "🔍 <b>Шаг 1/3 — монета</b>\n\n"
    "Введи тикер вручную (<code>BTC</code>, <code>ETH</code>, <code>SOL</code>…) "
    "или выбери из Top-10:"
)
ASK_TICKER_MANUAL = (
    "✏️ Введи тикер монеты (например: <code>BTC</code>, <code>ETH</code>, "
    "<code>SOL</code>):"
)
ASK_THRESHOLD = (
    "🎯 <b>Шаг 2/3 — порог изменения</b>\n\n"
    "Введите процент изменения для уведомления (например, <code>0.05</code>).\n"
    "Допустимо: положительное число, максимум 2 знака после запятой, до 100%."
)
ASK_INTERVAL = (
    "⏱ <b>Шаг 3/3 — период проверки</b>\n\n"
    "Как часто бот должен проверять цену:"
)
ASK_MANUAL_INTERVAL = (
    "✏️ Введи период проверки в <b>минутах</b> "
    "(от 1 до 43200, можно с суффиксами: <code>30</code>, <code>2ч</code>, "
    "<code>1д</code>):"
)
LIMIT_TEXT = (
    "⛔ У вас уже {limit} подписок. Удалите одну, чтобы добавить новую."
)


async def _active_subscriptions_count(session, user_id: int) -> int:
    """Считает активные подписки пользователя."""
    count = await session.scalar(
        select(func.count())
        .select_from(Subscription)
        .where(
            Subscription.user_id == user_id,
            Subscription.is_active.is_(True),
        )
    )
    return int(count or 0)


async def _show_ticker_step(callback: CallbackQuery, state: FSMContext) -> None:
    """Показывает шаг 1: Top-10 + ручной ввод."""
    coins = await coingecko.get_top_coins(10)
    await state.set_state(CreateSubscription.ticker)
    await callback.message.edit_text(
        ASK_TICKER, reply_markup=top_coins_kb(coins)
    )


async def _ask_threshold(callback: CallbackQuery, state: FSMContext, coin: CoinInfo) -> None:
    """Переход на шаг 2 (порог)."""
    await state.update_data(
        coin_id=coin.coin_id,
        ticker=coin.symbol,
        coin_name=coin.name,
    )
    await state.set_state(CreateSubscription.threshold)
    await callback.message.edit_text(ASK_THRESHOLD)


async def _ask_interval(callback: CallbackQuery, state: FSMContext) -> None:
    """Переход на шаг 3 (период проверки)."""
    await state.set_state(CreateSubscription.interval)
    await callback.message.edit_text(ASK_INTERVAL, reply_markup=interval_kb("new:int"))


async def _show_summary(callback: CallbackQuery, state: FSMContext) -> None:
    """Финальный шаг: сводка и подтверждение (ТЗ, п.2.4)."""
    data = await state.get_data()
    threshold = format_threshold(Decimal(str(data["threshold"])))
    await state.set_state(CreateSubscription.confirm)
    text = (
        "✅ <b>Подтверждение подписки</b>\n\n"
        f"Вы создаёте подписку на <b>{html_escape(str(data['ticker']))}</b> "
        f"({html_escape(str(data['coin_name']))})\n"
        f"с порогом <b>±{threshold}%</b> "
        f"каждые <b>{interval_label(int(data['interval_minutes']))}</b>"
    )
    await callback.message.edit_text(text, reply_markup=confirm_kb())


# --- шаг 1: вход в диалог --------------------------------------------------
@router.callback_query(F.data == "menu:add")
async def cb_add_subscription(callback: CallbackQuery, state: FSMContext) -> None:
    """Кнопка «➕ Добавить подписку»: проверка лимита и шаг 1."""
    assert callback.from_user is not None
    await state.clear()

    async with SessionLocal() as session:
        await get_or_create_user(session, callback.from_user)
        count = await _active_subscriptions_count(session, callback.from_user.id)
        await session.commit()

    if count >= settings.max_subscriptions:
        await callback.answer(
            LIMIT_TEXT.format(limit=settings.max_subscriptions),
            show_alert=True,
        )
        return

    await callback.answer()
    await _show_ticker_step(callback, state)


@router.callback_query(F.data == "coin:refresh")
async def cb_refresh_top(callback: CallbackQuery, state: FSMContext) -> None:
    """Обновляет Top-10 (сбрасывает кэш)."""
    from bot.services.redis_client import get_redis

    await get_redis().delete("top:10")
    await callback.answer("Обновляю список…")
    await _show_ticker_step(callback, state)


@router.callback_query(F.data == "coin:custom")
async def cb_manual_ticker(callback: CallbackQuery) -> None:
    """Пользователь хочет ввести тикер вручную."""
    await callback.answer()
    await callback.message.edit_text(ASK_TICKER_MANUAL)


@router.callback_query(
    CreateSubscription.ticker, F.data.startswith("coin:")
)
async def cb_pick_coin(callback: CallbackQuery, state: FSMContext) -> None:
    """Выбор монеты из Top-10 inline-кнопками."""
    coin_id = callback.data.split(":", 1)[1]
    if coin_id in {"custom", "refresh"}:
        return

    # Берём имя/символ из уже загруженного Top-10 (без лишнего запроса)
    coins = await coingecko.get_top_coins(10)
    coin = next((c for c in coins if c.coin_id == coin_id), None)
    if coin is None:
        coin = CoinInfo(coin_id=coin_id, symbol=coin_id[:4].upper(), name=coin_id)

    await callback.answer(f"Выбрано: {coin.symbol}")
    await _ask_threshold(callback, state, coin)


@router.message(CreateSubscription.ticker, F.text, not_command)
async def process_ticker(message: Message, state: FSMContext) -> None:
    """Ручной ввод тикера -> поиск в CoinGecko."""
    query = (message.text or "").strip()
    if not query:
        return

    coin = await coingecko.resolve_ticker(query)
    if coin is None:
        await message.answer(
            "❌ Монета не найдена. Проверьте тикер и попробуйте ещё раз "
            "(например: <code>BTC</code>, <code>ETH</code>, <code>SOL</code>)."
        )
        return

    # Сообщение о выборе + переход на шаг 2
    await state.update_data(
        coin_id=coin.coin_id, ticker=coin.symbol, coin_name=coin.name
    )
    await state.set_state(CreateSubscription.threshold)
    await message.answer(
        f"✅ Выбрано: <b>{html_escape(coin.symbol)}</b> "
        f"({html_escape(coin.name)})\n\n{ASK_THRESHOLD}"
    )


# --- шаг 2: порог ----------------------------------------------------------
@router.message(CreateSubscription.threshold, F.text, not_command)
async def process_threshold(message: Message, state: FSMContext) -> None:
    """Валидация и сохранение порога изменения (%)."""
    threshold = parse_threshold(message.text or "")
    if threshold is None:
        await message.answer(
            "❌ Некорректное значение. Введите положительное число с "
            "максимум 2 знаками после запятой, например <code>0.05</code>."
        )
        return

    await state.update_data(threshold=str(threshold))
    await state.set_state(CreateSubscription.interval)
    await message.answer(ASK_INTERVAL, reply_markup=interval_kb("new:int"))


# --- шаг 3: период ---------------------------------------------------------
@router.callback_query(
    CreateSubscription.interval, F.data.startswith("new:int:")
)
async def process_interval(callback: CallbackQuery, state: FSMContext) -> None:
    """Период из кнопок либо переход к ручному вводу."""
    raw = callback.data.split(":")[-1]

    if raw == "manual":
        await callback.answer()
        await state.set_state(CreateSubscription.manual_interval)
        await callback.message.edit_text(ASK_MANUAL_INTERVAL)
        return

    minutes = parse_minutes(raw)
    if minutes is None:
        await callback.answer("Некорректный период", show_alert=True)
        return

    await callback.answer(f"Период: {interval_label(minutes)}")
    await state.update_data(interval_minutes=minutes)
    await _show_summary(callback, state)


@router.message(CreateSubscription.manual_interval, F.text, not_command)
async def process_manual_interval(message: Message, state: FSMContext) -> None:
    """Ручной ввод периода в минутах."""
    minutes = parse_minutes(message.text or "")
    if minutes is None:
        await message.answer(
            "❌ Введите целое число от 1 до 43200 (минут). "
            "Можно с суффиксом: <code>30</code>, <code>2ч</code>, <code>1д</code>."
        )
        return

    await state.update_data(interval_minutes=minutes)
    await state.set_state(CreateSubscription.confirm)

    data = await state.get_data()
    threshold = format_threshold(Decimal(str(data["threshold"])))
    text = (
        "✅ <b>Подтверждение подписки</b>\n\n"
        f"Вы создаёте подписку на <b>{html_escape(str(data['ticker']))}</b> "
        f"({html_escape(str(data['coin_name']))})\n"
        f"с порогом <b>±{threshold}%</b> "
        f"каждые <b>{interval_label(minutes)}</b>"
    )
    await message.answer(text, reply_markup=confirm_kb())


# --- шаг 4: подтверждение --------------------------------------------------
@router.callback_query(CreateSubscription.confirm, F.data == "new:confirm")
async def confirm_create(callback: CallbackQuery, state: FSMContext) -> None:
    """Сохраняет подписку в БД и заполняет базовую цену."""
    assert callback.from_user is not None
    data = await state.get_data()

    if not {"coin_id", "ticker", "threshold", "interval_minutes"} <= data.keys():
        await callback.answer("Диалог устарел, начните заново", show_alert=True)
        await state.clear()
        return

    threshold = Decimal(str(data["threshold"]))
    minutes = int(data["interval_minutes"])
    base_price: Decimal | None = None  # текущая цена монеты на момент создания

    async with SessionLocal() as session:
        user = await get_or_create_user(session, callback.from_user)
        count = await _active_subscriptions_count(session, user.id)

        if count >= settings.max_subscriptions:
            await session.commit()
            await callback.answer(
                LIMIT_TEXT.format(limit=settings.max_subscriptions),
                show_alert=True,
            )
            return

        sub = Subscription(
            user_id=user.id,
            ticker=str(data["ticker"]),
            coin_id=str(data["coin_id"]),
            coin_name=str(data["coin_name"]),
            threshold_percent=threshold,
            check_interval_minutes=minutes,
            is_active=True,
            next_check_at=utcnow() + timedelta(minutes=minutes),
            created_at=utcnow(),
        )
        session.add(sub)
        await session.flush()

        # Первая проверка: фиксируем текущую цену как базовую (без алерта)
        try:
            _, base_price = await force_check_subscription(
                callback.bot, session, sub
            )
        except Exception as exc:  # noqa: BLE001
            log.warning("Первичная проверка цены не удалась: %s", exc)

        if base_price is None:
            base_price = sub.last_price  # fallback: цена уже могла быть в модели

        # Геймификация: «Аналитик» при 5+ подписках
        granted = await achievements.check_subscription_achievements(session, user.id)
        await session.commit()

    await state.clear()
    await callback.answer("✅ Подписка создана")

    price_line = (
        f"Текущая цена: <code>{format_price(base_price)}</code>\n"
        if base_price is not None
        else ""
    )

    text = (
        f"✅ <b>Подписка создана</b>\n\n"
        f"Монета: <b>{html_escape(str(data['ticker']))}</b> "
        f"({html_escape(str(data['coin_name']))})\n"
        f"Порог: <b>±{format_threshold(threshold)}%</b>\n"
        f"Период: <b>{interval_label(minutes)}</b>\n"
        f"{price_line}\n"
        "Базовая цена зафиксирована, бот уже следит за рынком.\n"
        "Цену всегда можно посмотреть в «📊 Мои подписки»."
    )
    await callback.message.edit_text(
        text,
        reply_markup=_after_create_keyboard(),
    )

    for info in granted:
        await callback.message.answer(
            f"🏆 Достижение разблокировано: {info.emoji} <b>{info.title}</b>\n"
            f"<i>{info.description}</i>"
        )


@router.callback_query(F.data.startswith("new:cancel"))
async def cancel_create(callback: CallbackQuery, state: FSMContext) -> None:
    """Отмена диалога создания/редактирования."""
    await state.clear()
    await callback.answer("Отменено")
    if callback.message is not None:
        await callback.message.edit_text(
            "❌ Действие отменено.", reply_markup=main_menu_kb()
        )


def _after_create_keyboard():
    """Кнопки после успешного создания подписки."""
    from aiogram.utils.keyboard import InlineKeyboardBuilder

    kb = InlineKeyboardBuilder()
    kb.button(text="📊 Мои подписки", callback_data="subs:list")
    kb.button(text="➕ Ещё подписка", callback_data="menu:add")
    kb.adjust(1)
    return kb.as_markup()
