"""Сквозной тест диалогов: /start -> создание подписки -> управление -> достижения.

Эмулирует Telegram API (мок-сессия) и прогоняет реальный диспетчер
`bot.main.build_dispatcher()` с реальными PostgreSQL и Redis.
Запуск:  python dialog_test.py
"""

from __future__ import annotations

import asyncio
import os
import sys
import uuid
from datetime import datetime, timezone

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

os.environ["BOT_TOKEN"] = "000000:TEST-TOKEN"
os.environ["ADMIN_ID"] = "1"
os.environ["DATABASE_URL"] = (
    "postgresql+asyncpg://postgres:postgres@localhost:5432/cryptopulse"
)
os.environ["REDIS_URL"] = "redis://localhost:6379"

from aiogram import Bot  # noqa: E402
from aiogram.client.session.base import BaseSession  # noqa: E402
from aiogram.types import (  # noqa: E402
    CallbackQuery,
    Chat,
    ChatMemberLeft,
    ChatMemberMember,
    ChatMemberUpdated,
    InlineKeyboardMarkup,
    Message,
    MessageOriginUser,
    Update,
    User,
)
from sqlalchemy import delete, select  # noqa: E402

from bot.db.models import Subscription, User as DbUser  # noqa: E402
from bot.db.session import SessionLocal, engine  # noqa: E402
from bot.services.coingecko import coingecko  # noqa: E402
from bot.services.redis_client import init_redis  # noqa: E402

TEST_USER_ID = 777001
failures: list[str] = []


def check(label: str, ok: bool, detail: str = "") -> None:
    print(f"{'OK  ' if ok else 'FAIL'} | {label}" + (f" — {detail}" if detail else ""))
    if not ok:
        failures.append(label)


class MockSession(BaseSession):
    """Минимальная реализация API-сессии Telegram."""

    def __init__(self) -> None:
        super().__init__()
        self.sent: list[object] = []
        self.edits: list[object] = []

    async def make_request(self, bot, method, timeout=None):  # noqa: ANN001
        name = type(method).__name__

        if name == "GetMe":
            return User(
                id=1, is_bot=True, first_name="CryptoPulse",
                username="cryptopulse_test_bot",
            )

        if name == "SendMessage":
            self.sent.append(method)
            return _message(method.chat_id, method.text, message_id=len(self.sent))

        if name == "EditMessageText":
            self.edits.append(method)
            return _message(method.chat_id, method.text, message_id=method.message_id)

        if name == "AnswerCallbackQuery":
            return True

        if name in {"DeleteMessage", "SendChatAction"}:
            return True

        raise AssertionError(f"Неожиданный вызов API: {name}")

    async def close(self) -> None:
        return None

    async def stream_content(self, *args, **kwargs):  # noqa: ANN002, ANN003
        """Заглушка потоковой загрузки (в тесте не используется)."""
        if False:  # pragma: no cover
            yield b""


def _message(chat_id: int, text: str, message_id: int = 1) -> Message:
    return Message(
        message_id=message_id,
        date=datetime.now(timezone.utc),
        chat=Chat(id=chat_id, type="private"),
        from_user=User(id=1, is_bot=True, first_name="CryptoPulse"),
        text=text,
    )


def _text_of_last(sent: list[object]) -> str:
    if not sent:
        return ""
    return str(getattr(sent[-1], "text", ""))


def _markup_of_last(sent: list[object]) -> InlineKeyboardMarkup | None:
    if not sent:
        return None
    return getattr(sent[-1], "reply_markup", None)


def _callback(data: str, message: Message, update_id: int) -> Update:
    return Update(
        update_id=update_id,
        callback_query=CallbackQuery(
            id=str(update_id),
            from_user=User(
                id=TEST_USER_ID, is_bot=False, first_name="Тест", username="dialog_test"
            ),
            chat_instance="test-chat",
            data=data,
            message=message,
        ),
    )


def _message_update(text: str, update_id: int) -> Update:
    return Update(
        update_id=update_id,
        message=Message(
            message_id=update_id,
            date=datetime.now(timezone.utc),
            chat=Chat(id=TEST_USER_ID, type="private"),
            from_user=User(
                id=TEST_USER_ID, is_bot=False, first_name="Тест", username="dialog_test"
            ),
            text=text,
        ),
    )


async def run() -> None:
    # Чистим за собой от прошлых прогонов
    async with SessionLocal() as session:
        await session.execute(delete(DbUser).where(DbUser.id == TEST_USER_ID))
        await session.commit()

    await init_redis()
    await coingecko.startup()

    from bot.main import build_dispatcher

    session_api = MockSession()
    bot = Bot(token=os.environ["BOT_TOKEN"], session=session_api)
    dp = build_dispatcher()

    uid = 1

    async def send(update: Update) -> None:
        nonlocal uid
        uid += 1
        await dp.feed_update(bot, update)

    # --- 1. Онбординг -------------------------------------------------------
    await send(_message_update("/start", uid))
    text = _text_of_last(session_api.sent)
    markup = _markup_of_last(session_api.sent)
    check("/start: приветствие", "CryptoPulse" in text, text.splitlines()[0])
    check("/start: 3 кнопки меню",
          markup is not None and len(markup.inline_keyboard) == 3,
          str([b.text for row in (markup.inline_keyboard if markup else []) for b in row]))

    async with SessionLocal() as session:
        db_user = await session.get(DbUser, TEST_USER_ID)
        check("профиль создан в БД", db_user is not None)
        check("username сохранён", db_user is not None and db_user.username == "dialog_test")

    # --- 2. Создание подписки ----------------------------------------------
    menu_msg = _message(TEST_USER_ID, "меню", message_id=100)
    await send(_callback("menu:add", menu_msg, uid))
    text = _text_of_last(session_api.edits)
    check("шаг 1: выбор монеты", "Шаг 1/3" in text, text.splitlines()[0])
    markup = _markup_of_last(session_api.edits)
    check("шаг 1: кнопки Top-10", markup is not None and len(markup.inline_keyboard) >= 6,
          f"{len(markup.inline_keyboard) if markup else 0} рядов")

    step_msg = _message(TEST_USER_ID, text, message_id=100)
    await send(_callback("coin:bitcoin", step_msg, uid))
    text = _text_of_last(session_api.edits)
    check("шаг 2: запрос порога", "Шаг 2/3" in text, text.splitlines()[0])

    await send(_message_update("0.5", uid))
    text = _text_of_last(session_api.sent)
    check("шаг 3: периоды проверки", "Шаг 3/3" in text, text.splitlines()[0])
    markup = _markup_of_last(session_api.sent)
    labels = [b.text for row in (markup.inline_keyboard if markup else []) for b in row]
    check("шаг 3: кнопки 5/10 мин, час, день, вручную",
          labels == ["⏱ 5 минут", "⏱ 10 минут", "⏱ 1 час", "⏱ 1 день", "✏️ Ввести вручную"],
          str(labels))

    await send(_callback("new:int:5", step_msg, uid))
    text = _text_of_last(session_api.edits)
    check("шаг 4: сводка", "Подтверждение подписки" in text and "BTC" in text
          and "±0.5%" in text and "5 мин." in text,
          text.replace("\n", " | ")[:130])
    markup = _markup_of_last(session_api.edits)
    btns = [b.text for row in (markup.inline_keyboard if markup else []) for b in row]
    check("шаг 4: кнопки Подтвердить/Отмена", btns == ["✅ Подтвердить", "❌ Отмена"], str(btns))

    await send(_callback("new:confirm", step_msg, uid))
    text = _text_of_last(session_api.edits)
    check("подписка создана", "Подписка создана" in text, text.splitlines()[0])

    async with SessionLocal() as session:
        subs = (await session.execute(
            select(Subscription).where(Subscription.user_id == TEST_USER_ID)
        )).scalars().all()
        check("подписка в БД", len(subs) == 1, f"{len(subs)} подписок")
        check("поля подписки корректны",
              subs and subs[0].ticker == "BTC" and subs[0].coin_id == "bitcoin"
              and str(subs[0].threshold_percent) == "0.5000"
              and subs[0].check_interval_minutes == 5,
              str((subs[0].ticker, subs[0].threshold_percent,
                   subs[0].check_interval_minutes) if subs else None))
        check("базовая цена зафиксирована", bool(subs and subs[0].last_price),
              str(subs[0].last_price if subs else None))
        sub_uuid = str(subs[0].id) if subs else ""

    # --- 3. Валидация порога ------------------------------------------------
    await send(_callback("menu:add", menu_msg, uid))
    await send(_callback("coin:bitcoin", step_msg, uid))  # состояние -> порог
    await send(_message_update("100500", uid))  # больше 100 -> ошибка
    text = _text_of_last(session_api.sent)
    check("порог >100 отклонён", "Некорректное значение" in text, text.splitlines()[0])
    await send(_message_update("-5", uid))
    text = _text_of_last(session_api.sent)
    check("отрицательный порог отклонён", "Некорректное значение" in text)
    await send(_message_update("0.005", uid))
    text = _text_of_last(session_api.sent)
    check("3 знака после запятой отклонены", "Некорректное значение" in text)
    await send(_message_update("/start", uid))  # выход из диалога

    # --- 4. Список и управление --------------------------------------------
    await send(_message_update("/subscriptions", uid))
    text = _text_of_last(session_api.sent)
    check("/subscriptions: список", "Мои подписки" in text and "BTC" in text,
          text.replace("\n", " | "))
    markup = _markup_of_last(session_api.sent)
    check("в списке кнопка подписки",
          markup is not None and markup.inline_keyboard
          and markup.inline_keyboard[0][0].callback_data == f"subs:open:{sub_uuid}",
          markup.inline_keyboard[0][0].callback_data if markup else "")

    card_msg = _message(TEST_USER_ID, text, message_id=200)
    await send(_callback(f"subs:open:{sub_uuid}", card_msg, uid))
    text = _text_of_last(session_api.edits)
    check("карточка подписки", "BTC" in text and "Порог" in text and "Период" in text,
          text.replace("\n", " | "))

    # 4.1. Изменение порога
    await send(_callback(f"sub:thr:{sub_uuid}", card_msg, uid))
    text = _text_of_last(session_api.edits)
    check("запрос нового порога", "Новый порог" in text, text.splitlines()[0])
    await send(_message_update("2", uid))
    text = _text_of_last(session_api.sent)
    check("порог обновлён", "Порог обновлён" in text and "±2%" in text, text.splitlines()[0])

    # 4.2. Изменение периода кнопками
    card_msg2 = _message(TEST_USER_ID, text, message_id=201)
    await send(_callback(f"sub:int:{sub_uuid}", card_msg2, uid))
    text = _text_of_last(session_api.edits)
    check("выбор периода", "Период проверки" in text, text.splitlines()[0])
    await send(_callback(f"sub:int:{sub_uuid}:60", card_msg2, uid))
    async with SessionLocal() as session:
        sub = await session.get(Subscription, uuid.UUID(sub_uuid))
        check("период изменён на 60 мин", sub.check_interval_minutes == 60,
              str(sub.check_interval_minutes))

    # 4.3. Ручной ввод периода
    await send(_callback(f"sub:int:{sub_uuid}:manual", card_msg2, uid))
    text = _text_of_last(session_api.edits)
    check("ручной ввод периода", "минутах" in text, text.splitlines()[0])
    await send(_message_update("2ч", uid))
    async with SessionLocal() as session:
        sub = await session.get(Subscription, uuid.UUID(sub_uuid))
        check("период из '2ч' -> 120 мин", sub.check_interval_minutes == 120,
              str(sub.check_interval_minutes))

    # 4.4. Пауза и возобновление
    await send(_callback(f"sub:pause:{sub_uuid}", card_msg2, uid))
    async with SessionLocal() as session:
        sub = await session.get(Subscription, uuid.UUID(sub_uuid))
        check("пауза включена", sub.is_active is False)
    await send(_callback(f"sub:resume:{sub_uuid}", card_msg2, uid))
    async with SessionLocal() as session:
        sub = await session.get(Subscription, uuid.UUID(sub_uuid))
        check("возобновление работает", sub.is_active is True)

    # 4.5. Удаление с подтверждением
    await send(_callback(f"sub:del:{sub_uuid}", card_msg2, uid))
    text = _text_of_last(session_api.edits)
    check("подтверждение удаления", "Удалить подписку" in text, text.splitlines()[0])
    markup = _markup_of_last(session_api.edits)
    btns = [b.text for row in (markup.inline_keyboard if markup else []) for b in row]
    check("кнопки удаления", btns == ["🗑 Да, удалить", "❌ Отмена"], str(btns))
    await send(_callback(f"sub:del:{sub_uuid}:yes", card_msg2, uid))
    async with SessionLocal() as session:
        left = (await session.execute(
            select(Subscription).where(Subscription.user_id == TEST_USER_ID)
        )).scalars().all()
        check("подписка удалена", len(left) == 0, f"осталось {len(left)}")

    # --- 5. Достижения ------------------------------------------------------
    await send(_message_update("/achievements", uid))
    text = _text_of_last(session_api.sent)
    check("/achievements: страница", "Достижения" in text, text.splitlines()[0])
    check("все 4 достижения перечислены",
          all(name in text for name in ("Первый алерт", "Аналитик",
                                        "Серия наблюдений", "Трейдер")))

    # --- 6. Помощь и админка ------------------------------------------------
    await send(_message_update("/help", uid))
    text = _text_of_last(session_api.sent)
    check("/help", "Как пользоваться" in text, text.splitlines()[0])

    await send(_message_update("/admin", uid))
    text = _text_of_last(session_api.sent)
    check("/admin для админа (ADMIN_ID=1, а мы 777001)",
          "только администратору" in text, text.splitlines()[0])

    # --- 7. Админ-панель (от имени ADMIN_ID=1) -----------------------------
    async def admin_message(text: str, update_id: int) -> Update:
        return Update(
            update_id=update_id,
            message=Message(
                message_id=update_id,
                date=datetime.now(timezone.utc),
                chat=Chat(id=1, type="private"),
                from_user=User(id=1, is_bot=False, first_name="Admin"),
                text=text,
            ),
        )

    await send(await admin_message("/admin", uid))
    text = _text_of_last(session_api.sent)
    check("/admin: статистика", "статистика" in text and "Пользователей" in text,
          text.splitlines()[0])

    await send(await admin_message("/users", uid))
    text = _text_of_last(session_api.sent)
    check("/users: список", "Пользователи" in text and str(TEST_USER_ID) in text,
          text.replace("\n", " | ")[:110])

    # Форвард сообщения пользователя -> карточка (ТЗ, п.5.1)
    fwd = Message(
        message_id=9001,
        date=datetime.now(timezone.utc),
        chat=Chat(id=1, type="private"),
        from_user=User(id=1, is_bot=False, first_name="Admin"),
        forward_origin=MessageOriginUser(
            date=datetime.now(timezone.utc),
            sender_user=User(
                id=TEST_USER_ID, is_bot=False, first_name="Тест", username="dialog_test"
            ),
        ),
        text="пересланное сообщение",
    )
    await send(Update(update_id=uid, message=fwd))
    text = _text_of_last(session_api.sent)
    check("форвард -> карточка пользователя",
          "Карточка пользователя" in text and str(TEST_USER_ID) in text,
          text.replace("\n", " | ")[:110])
    check("в карточке есть блок подписок", "Активных подписок" in text,
          text.replace("\n", " | ")[:200])

    # --- 8. Пользователь заблокировал бота -> удаление профиля -------------
    blocked = Update(
        update_id=uid,
        my_chat_member=ChatMemberUpdated(
            chat=Chat(id=TEST_USER_ID, type="private"),
            from_user=User(
                id=TEST_USER_ID, is_bot=False, first_name="Тест", username="dialog_test"
            ),
            date=datetime.now(timezone.utc),
            old_chat_member=ChatMemberMember(
                user=User(id=1, is_bot=True, first_name="CryptoPulse")
            ),
            new_chat_member=ChatMemberLeft(
                user=User(id=1, is_bot=True, first_name="CryptoPulse")
            ),
        ),
    )
    await send(blocked)
    async with SessionLocal() as session:
        gone = await session.get(DbUser, TEST_USER_ID)
        check("блокировка бота удаляет профиль", gone is None, str(gone))

    # --- 9. Чистка ----------------------------------------------------------
    async with SessionLocal() as session:
        await session.execute(delete(DbUser).where(DbUser.id == TEST_USER_ID))
        await session.commit()

    await coingecko.shutdown()
    await bot.session.close()
    await engine.dispose()


asyncio.run(run())

print()
if failures:
    print(f"ИТОГ: {len(failures)} ошибок -> {failures}")
    sys.exit(1)
print("ИТОГ: сквозной тест диалогов пройден ✅")
