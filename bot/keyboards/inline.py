"""Инлайн-клавиатуры CryptoPulse.

Принятое соглашение о callback_data:
    menu:*      — главное меню
    coin:*      — выбор монеты при создании подписки
    new:*       — шаги создания подписки (FSM)
    subs:*      — список подписок
    sub:*       — действия над конкретной подпиской
"""

from __future__ import annotations

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup
from aiogram.utils.keyboard import InlineKeyboardBuilder

from bot.services.coingecko import CoinInfo
from bot.utils import format_threshold

# Периоды проверки: (подпись, минуты) — 5 и 10, час, сутки, ручной ввод
INTERVAL_CHOICES: tuple[tuple[str, int], ...] = (
    ("⏱ 5 минут", 5),
    ("⏱ 10 минут", 10),
    ("⏱ 1 час", 60),
    ("⏱ 1 день", 1440),
)


def main_menu_kb() -> InlineKeyboardMarkup:
    """Главное меню (ТЗ, модуль 1)."""
    kb = InlineKeyboardBuilder()
    kb.button(text="➕ Добавить подписку", callback_data="menu:add")
    kb.button(text="📊 Мои подписки", callback_data="menu:subs")
    kb.button(text="❓ Помощь", callback_data="menu:help")
    kb.adjust(1)
    return kb.as_markup()


def back_kb(callback: str = "menu:main", text: str = "⬅️ Назад") -> InlineKeyboardMarkup:
    """Кнопка «Назад»."""
    kb = InlineKeyboardBuilder()
    kb.button(text=text, callback_data=callback)
    kb.adjust(1)
    return kb.as_markup()


def cancel_kb() -> InlineKeyboardMarkup:
    """Кнопка отмены текущего диалога."""
    kb = InlineKeyboardBuilder()
    kb.button(text="❌ Отмена", callback_data="new:cancel")
    kb.adjust(1)
    return kb.as_markup()


def top_coins_kb(coins: list[CoinInfo], *, with_back: bool = True) -> InlineKeyboardMarkup:
    """Кнопки Top-10 монет + ручной ввод тикера."""
    kb = InlineKeyboardBuilder()
    for coin in coins:
        kb.button(
            text=f"{coin.symbol} · {coin.name}",
            callback_data=f"coin:{coin.coin_id}",
        )
    kb.adjust(2)
    kb.row(InlineKeyboardButton(text="✏️ Ввести тикер вручную", callback_data="coin:custom"))
    kb.row(InlineKeyboardButton(text="🔄 Обновить список", callback_data="coin:refresh"))
    if with_back:
        kb.row(InlineKeyboardButton(text="⬅️ Назад", callback_data="menu:main"))
    return kb.as_markup()


def interval_kb(prefix: str) -> InlineKeyboardMarkup:
    """Кнопки периода проверки.

    prefix — начало callback_data:
        "new:int"                -> при создании подписки
        f"sub:int:{sub_id}"      -> при редактировании подписки
    """
    kb = InlineKeyboardBuilder()
    for label, minutes in INTERVAL_CHOICES:
        kb.button(text=label, callback_data=f"{prefix}:{minutes}")
    kb.button(text="✏️ Ввести вручную", callback_data=f"{prefix}:manual")
    kb.adjust(2)
    return kb.as_markup()


def confirm_kb() -> InlineKeyboardMarkup:
    """Подтверждение создания подписки (ТЗ, шаг 4)."""
    kb = InlineKeyboardBuilder()
    kb.button(text="✅ Подтвердить", callback_data="new:confirm")
    kb.button(text="❌ Отмена", callback_data="new:cancel")
    kb.adjust(2)
    return kb.as_markup()


def subscriptions_list_kb(
    subs: list, *, can_add: bool = True
) -> InlineKeyboardMarkup:
    """Список подписок: каждая строка открывает карточку подписки."""
    kb = InlineKeyboardBuilder()
    for sub in subs:
        status = "✅" if sub.is_active else "⏸"
        kb.button(
            text=f"{status} {sub.ticker} · ±{format_threshold(sub.threshold_percent)}%",
            callback_data=f"subs:open:{sub.id}",
        )
    kb.adjust(1)
    if can_add:
        kb.row(InlineKeyboardButton(text="➕ Добавить подписку", callback_data="menu:add"))
    kb.row(InlineKeyboardButton(text="⬅️ В меню", callback_data="menu:main"))
    return kb.as_markup()


def subscription_actions_kb(sub_id: str, is_active: bool) -> InlineKeyboardMarkup:
    """Карточка подписки: редактирование, пауза, удаление (ТЗ, модуль 4)."""
    kb = InlineKeyboardBuilder()
    kb.button(text="✏️ Изменить порог", callback_data=f"sub:thr:{sub_id}")
    kb.button(text="⏱ Изменить период", callback_data=f"sub:int:{sub_id}")
    if is_active:
        kb.button(text="⏸ Пауза", callback_data=f"sub:pause:{sub_id}")
    else:
        kb.button(text="▶️ Возобновить", callback_data=f"sub:resume:{sub_id}")
    kb.button(text="🗑 Удалить", callback_data=f"sub:del:{sub_id}")
    kb.adjust(2)
    kb.row(InlineKeyboardButton(text="⬅️ К списку", callback_data="subs:list"))
    return kb.as_markup()


def delete_confirm_kb(sub_id: str) -> InlineKeyboardMarkup:
    """Точное подтверждение удаления подписки."""
    kb = InlineKeyboardBuilder()
    kb.button(text="🗑 Да, удалить", callback_data=f"sub:del:{sub_id}:yes")
    kb.button(text="❌ Отмена", callback_data=f"subs:open:{sub_id}")
    kb.adjust(2)
    return kb.as_markup()
