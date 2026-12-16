"""Интеграционный тест на реальном стеке: PostgreSQL + Redis (Docker).

Требует запущенных `docker compose up -d db redis`.
Запуск:  python postgres_test.py
"""

from __future__ import annotations

import asyncio
import os
import sys
import uuid
from datetime import timedelta
from decimal import Decimal

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

os.environ["BOT_TOKEN"] = "000000:TEST-TOKEN"
os.environ["ADMIN_ID"] = "1"
os.environ["DATABASE_URL"] = (
    "postgresql+asyncpg://postgres:postgres@localhost:5432/cryptopulse"
)
os.environ["REDIS_URL"] = "redis://localhost:6379"

from aiogram.fsm.storage.base import StorageKey  # noqa: E402
from aiogram.types import User as TgUser  # noqa: E402
from sqlalchemy import delete, select  # noqa: E402

from bot.db.base import Base, utcnow  # noqa: E402
from bot.db.models import Achievement, Subscription, User  # noqa: E402
from bot.db.session import SessionLocal, engine  # noqa: E402
from bot.fsm import RedisStorage  # noqa: E402
from bot.services import monitor  # noqa: E402
from bot.services.coingecko import coingecko  # noqa: E402
from bot.services.redis_client import close_redis, get_redis, init_redis  # noqa: E402
from bot.services.users import get_or_create_user, get_user_card  # noqa: E402

failures: list[str] = []


def check(label: str, ok: bool, detail: str = "") -> None:
    print(f"{'OK  ' if ok else 'FAIL'} | {label}" + (f" — {detail}" if detail else ""))
    if not ok:
        failures.append(label)


class FakeBot:
    def __init__(self) -> None:
        self.messages: list[dict] = []

    async def send_message(self, chat_id: int, text: str, reply_markup=None):
        self.messages.append({"chat_id": chat_id, "text": text})
        return object()


async def run() -> None:
    # 1. Redis: ping + схема БД
    await init_redis()
    await get_redis().ping()
    check("Redis отвечает", True)

    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    check("PostgreSQL: таблицы созданы", True)

    # 2. FSM-хранилище на реальном Redis
    storage = RedisStorage(get_redis())
    key = StorageKey(bot_id=1, chat_id=2, user_id=3)
    await storage.set_state(key, state="CreateSubscription:threshold")
    await storage.set_data(key, {"coin_id": "bitcoin", "threshold": "0.05"})
    state = await storage.get_state(key)
    data = await storage.get_data(key)
    check("FSM: состояние сохранилось", state == "CreateSubscription:threshold", str(state))
    check("FSM: data сохранилась", data.get("coin_id") == "bitcoin", str(data))
    await storage.update_data(key, {"interval_minutes": 5})
    data2 = await storage.get_data(key)
    check("FSM: update_data", data2.get("interval_minutes") == 5, str(data2))
    await storage.set_state(key, state=None)
    check("FSM: сброс состояния", await storage.get_state(key) is None)
    await get_redis().delete("fsm:1:2:3")

    # 3. Регистрация пользователя (upsert)
    tg_user = TgUser(id=888001, is_bot=False, first_name="Тест", username="pg_tester")
    async with SessionLocal() as session:
        user = await get_or_create_user(session, tg_user)
        await session.commit()
        check("пользователь создан в PostgreSQL", user.id == 888001)
        again = await get_or_create_user(session, tg_user)
        await session.commit()
        check("повторный /start не дублирует профиль", again.id == 888001)

    # 4. Реальная цена из CoinGecko
    await coingecko.startup()
    prices = await coingecko.get_prices(["bitcoin"])
    current = prices.get("bitcoin")
    check("получена реальная цена BTC", current is not None, str(current))
    if current is None:
        return

    # 5. Подписка, которая обязана выстрелить: last_price на 1% ниже текущей
    sub_id = uuid.uuid4()
    async with SessionLocal() as session:
        session.add(Subscription(
            id=sub_id,
            user_id=888001,
            ticker="BTC",
            coin_id="bitcoin",
            coin_name="Bitcoin",
            threshold_percent=Decimal("0.5"),
            check_interval_minutes=5,
            is_active=True,
            last_price=(current / Decimal("1.01")).quantize(Decimal("0.00000001")),
            next_check_at=utcnow() - timedelta(minutes=1),
            created_at=utcnow(),
        ))
        await session.commit()

    # 6. Проверка цен (реальный API, реальная БД, fake Telegram)
    bot = FakeBot()
    await monitor.check_due_subscriptions(bot)  # type: ignore[arg-type]
    alerts = [m for m in bot.messages if "📈" in m["text"] or "📉" in m["text"]]
    check("алерт отправлен через реальный стек", len(alerts) == 1,
          f"{len(alerts)} алертов / {len(bot.messages)} сообщ.")
    if alerts:
        text = alerts[0]["text"]
        check("формат алерта (цена, изменение, порог, время)",
              "$" in text and "%" in text and "Время:" in text,
              text.replace("\n", " | ")[:120])
        check("алерт ушёл владельцу подписки", alerts[0]["chat_id"] == 888001)

    async with SessionLocal() as session:
        sub = await session.get(Subscription, sub_id)
        check("last_price = текущая цена", sub is not None and sub.last_price == current,
              f"{sub.last_price if sub else None} vs {current}")
        check("next_check_at в будущем",
              sub is not None and sub.next_check_at > utcnow(),
              str(sub.next_check_at if sub else None))
        ach = (await session.execute(
            select(Achievement).where(Achievement.user_id == 888001)
        )).scalars().all()
        check("выдано first_alert", any(a.achievement_type == "first_alert" for a in ach))

    # 7. Админская карточка пользователя
    async with SessionLocal() as session:
        card = await get_user_card(session, 888001)
    check("карточка пользователя", card is not None and len(card[1]) >= 1,
          f"подписок: {len(card[1]) if card else 0}")

    # 8. Список подписок рендерится (текст + клавиатура)
    from bot.handlers.subscriptions import _list_payload

    payload = await _list_payload(888001)
    check("список подписок отрисован", payload is not None)
    if payload:
        text, keyboard = payload
        check("в списке есть тикер BTC", "BTC" in text, text.replace("\n", " | "))
        check("кнопки управления на месте",
              len(keyboard.inline_keyboard) >= 2,
              f"{len(keyboard.inline_keyboard)} рядов")

    # 9. Страница достижений рендерится
    from bot.handlers.achievements import _achievements_text

    ach_text = await _achievements_text(888001)
    check("страница достижений", "Достижения" in ach_text and "🎯" in ach_text)
    check("first_alert отмечен как полученный", "🏆" in ach_text)

    # 10. Очистка тестовых данных (каскад)
    async with SessionLocal() as session:
        await session.execute(delete(User).where(User.id == 888001))
        await session.commit()
        left = (await session.execute(
            select(Subscription).where(Subscription.user_id == 888001)
        )).scalars().all()
        check("очистка: подписки удалены каскадом", len(left) == 0)

    await coingecko.shutdown()
    await close_redis()
    await engine.dispose()


asyncio.run(run())

print()
if failures:
    print(f"ИТОГ: {len(failures)} ошибок -> {failures}")
    sys.exit(1)
print("ИТОГ: тест на реальном PostgreSQL + Redis пройден ✅")
