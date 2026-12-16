"""Общие утилиты форматирования сообщений."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation

from config import settings


def format_price(value: Decimal | float | None) -> str:
    """Форматирует цену: $67,450.12 (группировка разрядов, 2-8 знаков)."""
    if value is None:
        return "н/д"
    number = float(value)
    if number >= 1:
        text = f"{number:,.2f}"
    elif number >= 0.01:
        text = f"{number:,.4f}"
    else:
        # Очень дешёвые монеты (PEPE и т.п.) — больше знаков, но не бесконечно
        text = f"{number:.10f}".rstrip("0")
    return f"${text}"


def format_percent(value: Decimal | float, with_sign: bool = True) -> str:
    """Форматирует процент: +0.08% / -1.20%."""
    number = float(value)
    sign = ""
    if with_sign:
        sign = "+" if number >= 0 else ""
    return f"{sign}{number:.2f}%"


def format_threshold(value: Decimal | float) -> str:
    """Порог без лишних нулей: 0.05 -> "0.05", 1.00 -> "1"."""
    number = float(value)
    text = f"{number:.2f}".rstrip("0").rstrip(".")
    return text or "0"


def format_dt(value: datetime) -> str:
    """Человекочитаемая дата/время с учётом TIMEZONE_OFFSET_MINUTES из .env."""
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    local = value + timedelta(minutes=settings.timezone_offset_minutes)
    return local.strftime("%d.%m.%Y %H:%M")


def format_date(value: datetime) -> str:
    """Только дата, без времени."""
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    local = value + timedelta(minutes=settings.timezone_offset_minutes)
    return local.strftime("%d.%m.%Y")


def html_escape(text: str) -> str:
    """Экранирование для HTML parse_mode (Telegram)."""
    return (
        text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    )


def interval_label(minutes: int) -> str:
    """Человекочитаемый период проверки: 5 -> '5 мин.', 60 -> '1 час', 1440 -> '1 день'."""
    if minutes % 1440 == 0 and minutes >= 1440:
        days = minutes // 1440
        return f"{days} дн." if days > 1 else "1 день"
    if minutes % 60 == 0 and minutes >= 60:
        hours = minutes // 60
        return f"{hours} ч." if hours > 1 else "1 час"
    return f"{minutes} мин."


# --- валидаторы ввода -------------------------------------------------------

MAX_THRESHOLD = Decimal("100")
MAX_INTERVAL_MINUTES = 43200  # 30 дней


def parse_threshold(raw: str) -> Decimal | None:
    """Парсит порог изменения: положительное число, максимум 2 знака после запятой.

    Возвращает None, если значение некорректно.
    """
    text = (raw or "").strip().replace(",", ".").replace("%", "")
    try:
        value = Decimal(text)
    except (InvalidOperation, ValueError):
        return None
    if not value.is_finite() or value <= 0 or value > MAX_THRESHOLD:
        return None
    # Максимум 2 знака после запятой (ТЗ, п.2.2)
    if value != value.quantize(Decimal("0.01")):
        return None
    return value


def parse_minutes(raw: str) -> int | None:
    """Парсит период проверки в минутах: целое от 1 до 43200.

    Поддерживает суффиксы: 10м/10мин/10 минут, 2ч/2 часа, 1д/1 день.
    """
    text = (raw or "").strip().lower()
    multiplier = 1
    for suffix, factor in (
        ("дней", 1440), ("дня", 1440), ("день", 1440), ("дн", 1440), ("д", 1440),
        ("часов", 60), ("часа", 60), ("час", 60), ("ч", 60),
        ("минут", 1), ("минуты", 1), ("минута", 1), ("мин", 1), ("м", 1),
    ):
        if text.endswith(suffix):
            multiplier = factor
            text = text[: -len(suffix)].strip()
            break

    try:
        minutes = int(Decimal(text.replace(",", ".")))
    except (InvalidOperation, ValueError):
        return None

    minutes *= multiplier
    if 1 <= minutes <= MAX_INTERVAL_MINUTES:
        return minutes
    return None
