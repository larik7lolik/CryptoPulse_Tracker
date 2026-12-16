"""Система достижений (геймификация).

Достижения выдаются событийно:
* first_alert      — пользователю отправлен первый алерт;
* five_subscriptions — у пользователя >= 5 подписок;
* week_streak      — 7 дней подряд активными подписками (счётчик в Redis);
* thirty_days      — 30 дней с момента регистрации.

Разблокировка идемпотентна: уникальный индекс (user_id, achievement_type)
в БД не даёт выдать достижение дважды.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import timedelta

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from bot.db.base import utcnow
from bot.db.models import Achievement, Subscription, User
from bot.services.redis_client import get_redis

log = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class AchievementInfo:
    code: str
    emoji: str
    title: str
    description: str


ACHIEVEMENTS: tuple[AchievementInfo, ...] = (
    AchievementInfo(
        "first_alert",
        "🎯",
        "Первый алерт",
        "Получено первое уведомление о изменении цены",
    ),
    AchievementInfo(
        "five_subscriptions",
        "📊",
        "Аналитик",
        "Создано 5 подписок одновременно",
    ),
    AchievementInfo(
        "week_streak",
        "🔥",
        "Серия наблюдений",
        "7 дней подряд с активными подписками",
    ),
    AchievementInfo(
        "thirty_days",
        "💎",
        "Трейдер",
        "30 дней с момента регистрации",
    ),
)

ACHIEVEMENT_BY_CODE: dict[str, AchievementInfo] = {a.code: a for a in ACHIEVEMENTS}


async def unlock(
    session: AsyncSession, user_id: int, code: str, details: str | None = None
) -> bool:
    """Пытается выдать достижение. True — если оно было разблокировано сейчас."""
    if code not in ACHIEVEMENT_BY_CODE:
        return False

    existing = await session.scalar(
        select(Achievement.id).where(
            Achievement.user_id == user_id,
            Achievement.achievement_type == code,
        )
    )
    if existing is not None:
        return False

    session.add(
        Achievement(user_id=user_id, achievement_type=code, details=details)
    )
    await session.flush()
    log.info("Достижение выдано: user=%s achievement=%s", user_id, code)
    return True


async def unlocked_codes(session: AsyncSession, user_id: int) -> set[str]:
    """Множество уже разблокированных кодов пользователя."""
    rows = await session.scalars(
        select(Achievement.achievement_type).where(Achievement.user_id == user_id)
    )
    return set(rows.all())


async def check_subscription_achievements(
    session: AsyncSession, user_id: int
) -> list[AchievementInfo]:
    """Проверяет достижения, зависящие от количества подписок."""
    granted: list[AchievementInfo] = []

    count = await session.scalar(
        select(func.count())
        .select_from(Subscription)
        .where(
            Subscription.user_id == user_id,
            Subscription.is_active.is_(True),
        )
    )
    if (count or 0) >= 5 and await unlock(session, user_id, "five_subscriptions"):
        granted.append(ACHIEVEMENT_BY_CODE["five_subscriptions"])

    return granted


async def check_time_achievements(
    session: AsyncSession, user_id: int
) -> list[AchievementInfo]:
    """Проверяет достижения, привязанные ко времени (30 дней использования)."""
    granted: list[AchievementInfo] = []

    user = await session.get(User, user_id)
    if user is None:
        return granted

    age = utcnow() - (user.created_at or utcnow())
    if age >= timedelta(days=30) and await unlock(
        session, user_id, "thirty_days", details=f"Стаж: {age.days} дней"
    ):
        granted.append(ACHIEVEMENT_BY_CODE["thirty_days"])

    return granted


# --- "Серия наблюдений" (7 дней подряд) ------------------------------------
STREAK_PREFIX = "achievements:streak"


def _streak_key(user_id: int) -> str:
    return f"{STREAK_PREFIX}:{user_id}"


async def register_daily_activity(user_id: int) -> None:
    """Отмечает сегодняшний день в Redis-множестве активности пользователя."""
    today = utcnow().date().isoformat()
    redis = get_redis()
    await redis.sadd(_streak_key(user_id), today)
    # храним только последние 60 дней, чтобы множество не росло бесконечно
    await redis.expire(_streak_key(user_id), 60 * 24 * 3600)


async def _current_streak_days(user_id: int) -> int:
    """Считает непрерывную серию дней, начиная с сегодняшнего/вчерашнего."""
    redis = get_redis()
    raw: set[str] = await redis.smembers(_streak_key(user_id))
    days = set(raw)

    streak = 0
    cursor = utcnow().date()
    # Если сегодня ещё не было активности — серия может начинаться вчера
    if cursor.isoformat() not in days:
        cursor -= timedelta(days=1)

    while cursor.isoformat() in days:
        streak += 1
        cursor -= timedelta(days=1)
    return streak


async def check_streak(session: AsyncSession, user_id: int) -> list[AchievementInfo]:
    """Выдаёт 🔥 «Серия наблюдений» при 7 днях подряд."""
    if await _current_streak_days(user_id) < 7:
        return []
    if await unlock(session, user_id, "week_streak"):
        return [ACHIEVEMENT_BY_CODE["week_streak"]]
    return []


async def streak_days(user_id: int) -> int:
    """Текущая длина серии (для отображения в /achievements)."""
    return await _current_streak_days(user_id)
