"""Интеграционный тест: SQLite + Redis-заглушка + движок мониторинга.

Проверяет "боевую" логику без Telegram/Postgres/Redis:
    python integration_test.py
"""

from __future__ import annotations

import asyncio
import os
import sys
import uuid
from datetime import timedelta, timezone
from decimal import Decimal

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

# --- окружение ДО импорта модулей приложения -------------------------------
os.environ["BOT_TOKEN"] = "000000:TEST-TOKEN"
os.environ["ADMIN_ID"] = "1"
os.environ["DATABASE_URL"] = "sqlite+aiosqlite:///./_integration_test.sqlite3"
os.environ["REDIS_URL"] = "redis://localhost:6379/0"

# --- Redis-заглушка в памяти ----------------------------------------------
import bot.services.redis_client as redis_client  # noqa: E402


class FakeRedis:
    """Минимальный in-memory аналог redis.asyncio."""

    def __init__(self) -> None:
        self.store: dict[str, object] = {}

    async def get(self, key: str):
        value = self.store.get(key)
        return value if isinstance(value, str) else None

    async def set(self, key: str, value: str, ex: int | None = None):
        self.store[key] = value

    async def delete(self, *keys: str):
        for key in keys:
            self.store.pop(key, None)

    async def sadd(self, key: str, member: str):
        self.store.setdefault(key, set()).add(member)

    async def smembers(self, key: str) -> set:
        return set(self.store.get(key, set()))  # type: ignore[arg-type]

    async def expire(self, key: str, ttl: int):
        return True

    async def ping(self):
        return True

    async def aclose(self):
        return None


redis_client.redis = FakeRedis()

# --- приложение ------------------------------------------------------------
from sqlalchemy import event, select  # noqa: E402

from bot.db.base import Base, utcnow  # noqa: E402
from bot.db.models import Achievement, Subscription, User  # noqa: E402
from bot.db.session import SessionLocal, engine  # noqa: E402
from bot.services import achievements as ach  # noqa: E402
from bot.services import monitor  # noqa: E402

# SQLite не включает FK по умолчанию — нужны для каскадного удаления
@event.listens_for(engine.sync_engine, "connect")
def _enable_sqlite_fks(dbapi_conn, _record):
    cursor = dbapi_conn.cursor()
    cursor.execute("PRAGMA foreign_keys=ON")
    cursor.close()


failures: list[str] = []


def check(label: str, ok: bool, detail: str = "") -> None:
    print(f"{'OK  ' if ok else 'FAIL'} | {label}" + (f" — {detail}" if detail else ""))
    if not ok:
        failures.append(label)


class FakeBot:
    """Заглушка бота: записывает отправленные сообщения."""

    def __init__(self) -> None:
        self.messages: list[dict] = []

    async def send_message(self, chat_id: int, text: str, reply_markup=None):
        self.messages.append(
            {"chat_id": chat_id, "text": text, "reply_markup": reply_markup}
        )
        return object()


async def fake_prices(_coin_ids: list[str]) -> dict[str, Decimal]:
    """Заглушка CoinGecko: детерминированная цена."""
    return {"bitcoin": Decimal("101"), "ethereum": Decimal("1000")}


async def run() -> None:
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
        await conn.run_sync(Base.metadata.create_all)
    check("схема БД создана", True)

    # 1. Регистрация пользователя
    async with SessionLocal() as session:
        user = User(id=999001, username="tester", first_name="Тест",
                    is_admin=True, created_at=utcnow(), last_active_at=utcnow())
        session.add(user)
        await session.commit()
    check("пользователь создан", True)

    # 2. Подписка "просрочена" и готова к проверке
    async with SessionLocal() as session:
        sub = Subscription(
            id=uuid.uuid4(),
            user_id=999001,
            ticker="BTC",
            coin_id="bitcoin",
            coin_name="Bitcoin",
            threshold_percent=Decimal("0.5"),
            check_interval_minutes=5,
            is_active=True,
            last_price=Decimal("100"),       # базовая цена
            next_check_at=utcnow() - timedelta(minutes=1),  # просрочена
            created_at=utcnow(),
        )
        session.add(sub)
        await session.commit()
        sub_id = sub.id

    # 3. Алерт: 100 -> 101 = +1% при пороге 0.5%
    monitor.coingecko.get_prices = fake_prices  # type: ignore[method-assign]
    bot = FakeBot()
    await monitor.check_due_subscriptions(bot)  # type: ignore[arg-type]

    alerts = [m for m in bot.messages if "📈" in m["text"] or "📉" in m["text"]]
    check("алерт отправлен", len(alerts) == 1, f"{len(alerts)} алертов из {len(bot.messages)}")
    check("вторым сообщением — поздравление с достижением",
          len(bot.messages) == 2 and "Достижение" in bot.messages[1]["text"],
          f"{len(bot.messages)} сообщ.")
    if alerts:
        text = alerts[0]["text"]
        check("в алерте рост 📈", "📈" in text and "растёт" in text, text.splitlines()[0])
        check("в алерте есть цена", "$101" in text)
        check("в алерте есть изменение +1.00%", "+1.00%" in text)
        check("в алерте есть порог 0.5%", "0.50%" in text)
        check("чат совпадает с user_id", alerts[0]["chat_id"] == 999001)
        check("кнопка графика", alerts[0]["reply_markup"] is not None)

    # 4. Состояние БД после проверки
    async with SessionLocal() as session:
        db_sub = await session.get(Subscription, sub_id)
        check("last_price обновлён", db_sub is not None and db_sub.last_price == Decimal("101"),
              str(db_sub.last_price if db_sub else None))
        # SQLite отдаёт наивные datetime (в Postgres — aware), нормализуем
        next_check = db_sub.next_check_at if db_sub else None
        if next_check is not None and next_check.tzinfo is None:
            next_check = next_check.replace(tzinfo=timezone.utc)
        check("next_check_at перенесён вперёд",
              next_check is not None and next_check > utcnow(),
              str(next_check))

        # 5. Достижение «Первый алерт»
        rows = (await session.execute(
            select(Achievement).where(Achievement.user_id == 999001)
        )).scalars().all()
        check("выдано достижение first_alert",
              any(r.achievement_type == "first_alert" for r in rows))

    # 6. Повторная проверка с той же ценой -> без алерта
    async with SessionLocal() as session:
        db_sub = await session.get(Subscription, sub_id)
        db_sub.next_check_at = utcnow() - timedelta(minutes=1)
        await session.commit()

    bot2 = FakeBot()
    await monitor.check_due_subscriptions(bot2)  # type: ignore[arg-type]
    check("без роста алерта нет", len(bot2.messages) == 0, f"{len(bot2.messages)} сообщ.")

    # 7. Падение цены -> красный алерт
    async def falling_prices(_ids):
        return {"bitcoin": Decimal("99")}  # 101 -> 99 = -1.98%

    monitor.coingecko.get_prices = falling_prices  # type: ignore[method-assign]
    async with SessionLocal() as session:
        db_sub = await session.get(Subscription, sub_id)
        db_sub.next_check_at = utcnow() - timedelta(minutes=1)
        await session.commit()

    bot3 = FakeBot()
    await monitor.check_due_subscriptions(bot3)  # type: ignore[arg-type]
    check("алерт о падении отправлен", len(bot3.messages) == 1)
    if bot3.messages:
        text = bot3.messages[0]["text"]
        check("падение красное 📉", "📉" in text and "падает" in text, text.splitlines()[0])
        check("изменение отрицательное", "-1.98%" in text)

    # 8. Пауза: активные подписки не проверяются
    async with SessionLocal() as session:
        db_sub = await session.get(Subscription, sub_id)
        db_sub.is_active = False
        db_sub.next_check_at = utcnow() - timedelta(minutes=1)
        await session.commit()

    bot4 = FakeBot()
    await monitor.check_due_subscriptions(bot4)  # type: ignore[arg-type]
    check("подписка на паузе не проверяется", len(bot4.messages) == 0)

    # 9. Лимит 10 активных подписок (ТЗ, п.3.3)
    async with SessionLocal() as session:
        first = await session.get(Subscription, sub_id)
        first.is_active = True  # вернули из паузы (шаг 8)
        for i in range(9):
            session.add(Subscription(
                id=uuid.uuid4(), user_id=999001, ticker=f"C{i}", coin_id=f"coin-{i}",
                coin_name=f"Coin {i}", threshold_percent=Decimal("1"),
                check_interval_minutes=60, is_active=True,
                next_check_at=utcnow() + timedelta(hours=1), created_at=utcnow(),
            ))
        await session.commit()
        active = (await session.execute(
            select(Subscription).where(Subscription.user_id == 999001,
                                      Subscription.is_active.is_(True))
        )).scalars().all()
        check("10 активных подписок (лимит)", len(active) == 10, str(len(active)))

    # 10. Сери дней (🔥 «Серия наблюдений») в Redis-заглушке
    from datetime import datetime, timedelta as td

    for offset in range(7):
        day = (datetime.now() - td(days=offset)).date().isoformat()
        await redis_client.redis.sadd("achievements:streak:999001", day)  # type: ignore[attr-defined]
    check("стрик = 7 дней", await ach.streak_days(999001) == 7,
          str(await ach.streak_days(999001)))

    async with SessionLocal() as session:
        granted = await ach.check_streak(session, 999001)
        await session.commit()
    check("выдано достижение week_streak", len(granted) == 1,
          ", ".join(g.code for g in granted))

    # 11. Каскадное удаление пользователя (блокировка бота)
    from sqlalchemy import delete

    async with SessionLocal() as session:
        await session.execute(delete(User).where(User.id == 999001))
        await session.commit()
        left_subs = (await session.execute(
            select(Subscription).where(Subscription.user_id == 999001)
        )).scalars().all()
        left_ach = (await session.execute(
            select(Achievement).where(Achievement.user_id == 999001)
        )).scalars().all()
    check("после удаления пользователя нет подписок", len(left_subs) == 0)
    check("после удаления пользователя нет достижений", len(left_ach) == 0)

    await engine.dispose()


asyncio.run(run())

# убираем временный файл БД
for path in ("_integration_test.sqlite3",):
    if os.path.exists(path):
        os.remove(path)

print()
if failures:
    print(f"ИТОГ: {len(failures)} ошибок -> {failures}")
    sys.exit(1)
print("ИТОГ: интеграционные проверки пройдены ✅")
