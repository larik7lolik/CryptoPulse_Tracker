"""FSM-состояния диалогов бота (aiogram)."""

from __future__ import annotations

from aiogram.fsm.state import State, StatesGroup


class CreateSubscription(StatesGroup):
    """Пошаговое создание подписки (ТЗ, модуль 2)."""

    ticker = State()          # шаг 1: ввод тикера / выбор из Top-10
    threshold = State()       # шаг 2: порог изменения в %
    interval = State()        # шаг 3: период проверки
    manual_interval = State() # шаг 3.1: ручной ввод периода в минутах
    confirm = State()         # шаг 4: подтверждение


class EditThreshold(StatesGroup):
    """Редактирование порога существующей подписки."""

    value = State()


class EditInterval(StatesGroup):
    """Ручное редактирование периода существующей подписки."""

    value = State()
