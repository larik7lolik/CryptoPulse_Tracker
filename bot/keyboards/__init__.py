"""Инлайн-клавиатуры бота."""

from bot.keyboards.inline import (
    cancel_kb,
    confirm_kb,
    delete_confirm_kb,
    interval_kb,
    main_menu_kb,
    subscription_actions_kb,
    subscriptions_list_kb,
    top_coins_kb,
)

__all__ = [
    "main_menu_kb",
    "top_coins_kb",
    "interval_kb",
    "confirm_kb",
    "subscriptions_list_kb",
    "subscription_actions_kb",
    "delete_confirm_kb",
    "cancel_kb",
]
