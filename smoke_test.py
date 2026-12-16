"""Smoke-тест: импорты, регистрация роутеров, интерфейс FSM-хранилища.

Запуск:  python smoke_test.py   (не требует реального токена/БД/Redis)
"""

from __future__ import annotations

import os
import sys

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")  # Windows cp1251

os.environ.setdefault("BOT_TOKEN", "000000:TEST-TOKEN")
os.environ.setdefault("ADMIN_ID", "1")

import redis.asyncio as aioredis  # noqa: E402
from aiogram import Dispatcher  # noqa: E402
from aiogram.fsm.storage.base import BaseStorage  # noqa: E402

errors: list[str] = []


def check(label: str, ok: bool, detail: str = "") -> None:
    print(f"{'OK  ' if ok else 'FAIL'} | {label}" + (f" — {detail}" if detail else ""))
    if not ok:
        errors.append(label)


# 1. Импорт всех модулей
try:
    import importlib

    importlib.import_module("bot.main")  # проверка, что точка входа импортируется
    check("импорт bot.main", True)
except Exception as exc:  # noqa: BLE001
    check("импорт bot.main", False, repr(exc))
    sys.exit(1)

from bot.handlers import (  # noqa: E402
    achievements as ach_h,
    admin as admin_h,
    common as common_h,
    create as create_h,
    subscriptions as subs_h,
)

# 2. FSM-хранилище реализует интерфейс aiogram
st = None
try:
    from bot.fsm import RedisStorage

    st = RedisStorage(aioredis.from_url("redis://localhost:6379"))
    check("RedisStorage наследует BaseStorage", isinstance(st, BaseStorage))
    for method in ("set_state", "get_state", "set_data", "get_data",
                   "update_data", "close"):
        check(f"RedisStorage.{method}", callable(getattr(st, method, None)))
except Exception as exc:  # noqa: BLE001
    check("RedisStorage", False, repr(exc))

# 3. Регистрация роутеров в диспетчере
try:
    dp = Dispatcher(storage=st)
    for mod in (admin_h, common_h, create_h, subs_h, ach_h):
        dp.include_router(mod.router)
    check("роутеры подключены", len(dp.sub_routers) == 5,
          f"{len(dp.sub_routers)} роутеров")

    commands: set[str] = set()
    for router in dp.sub_routers:
        observer = router.observers["message"]
        for handler in observer.handlers:
            for flt in handler.filters:
                # aiogram оборачивает фильтр в FilterObject -> реальный объект в .callback
                target = getattr(flt, "callback", flt)
                for cmd in getattr(target, "commands", None) or []:
                    commands.add(str(cmd))
    print("     команды:", ", ".join(sorted(commands)))
    for needed in ("start", "help", "subscriptions", "achievements", "admin",
                   "users", "delete_user"):
        check(f"/{needed} зарегистрирован", needed in commands)
except Exception as exc:  # noqa: BLE001
    check("регистрация роутеров", False, repr(exc))

# 4. Валидаторы ввода
from bot.utils import parse_minutes, parse_threshold  # noqa: E402

cases_threshold = {
    "0.05": True, "1": True, "100": True, "0": False, "-1": False,
    "101": False, "0.005": False, "abc": False, "5%": True, "1,5": True,
}
for raw, expected in cases_threshold.items():
    got = parse_threshold(raw) is not None
    check(f"parse_threshold({raw!r}) == {expected}", got == expected)

cases_minutes = {
    "5": 5, "60": 60, "2ч": 120, "1д": 1440, "30 мин": 30,
    "1440": 1440, "0": None, "abc": None, "50000": None,
}
for raw, expected in cases_minutes.items():
    got = parse_minutes(raw)
    check(f"parse_minutes({raw!r}) == {expected}", got == expected, str(got))

# 5. Форматирование
from decimal import Decimal  # noqa: E402

from bot.utils import format_percent, format_price  # noqa: E402

check("format_price", format_price(Decimal("67450")) == "$67,450.00",
      format_price(Decimal("67450")))
check("format_percent(+)", format_percent(Decimal("0.08")) == "+0.08%")
check("format_percent(-)", format_percent(Decimal("-0.12")) == "-0.12%")

# 6. Схема БД и модели
from bot.db.base import Base  # noqa: E402
from bot.db.models import Subscription  # noqa: E402

tables = sorted(Base.metadata.tables)
check("таблицы БД", tables == ["achievements", "subscriptions", "users"], str(tables))
check("FK subscriptions -> users",
      "users.id" in [fk.target_fullname for fk in Subscription.__table__.c.user_id.foreign_keys])

# 7. Модель подписки: свойства
sub = Subscription(ticker="BTC", coin_id="bitcoin", coin_name="Bitcoin",
                   threshold_percent=Decimal("0.05"), check_interval_minutes=5,
                   is_active=True)
check("Subscription.interval_label(5)", sub.interval_label == "5 мин.")
sub.check_interval_minutes = 60
check("Subscription.interval_label(60)", sub.interval_label == "1 час")
sub.check_interval_minutes = 1440
check("Subscription.interval_label(1440)", sub.interval_label == "1 день")

# 8. Достижения
from bot.services.achievements import ACHIEVEMENTS  # noqa: E402

check("4 достижения", len(ACHIEVEMENTS) == 4,
      ", ".join(a.code for a in ACHIEVEMENTS))

print()
if errors:
    print(f"ИТОГ: {len(errors)} ошибок -> {errors}")
    sys.exit(1)
print("ИТОГ: все проверки пройдены ✅")
