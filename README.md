# CryptoPulse 📈

Telegram-бот — трекер цен криптовалют с алертами. Пользователь создаёт **подписки**
на монеты (до 10), задаёт **порог изменения в %** и **период проверки** — бот сам
следит за рынком через CoinGecko API и присылает уведомление при движении цены.

## ✨ Возможности

| Модуль | Описание |
|---|---|
| Онбординг | `/start`, автологин, главное меню (inline-кнопки) |
| Создание подписки | Пошаговый FSM-диалог: тикер → порог → период → подтверждение |
| Мониторинг | APScheduler + CoinGecko, кэш цен в Redis, уведомления 📈/📉 |
| Управление | `/subscriptions`: порог, период, пауза, удаление |
| Админка | `/admin`, `/users`, `/delete_user`, карточка по форварду сообщения |
| Геймификация | `/achievements`: 🎯 📊 🔥 💎 |
| Безопасность | Удаление профиля, если пользователь заблокировал бота |

## 🛠 Стек

Python 3.11+ · aiogram 3.x · PostgreSQL (SQLAlchemy 2.0 async + asyncpg) ·
Redis · APScheduler · CoinGecko API · Docker

## 📁 Структура проекта

```
CryptoPulse/
├── config.py                 # настройки из .env
├── requirements.txt
├── docker-compose.yml        # bot + postgres + redis
├── Dockerfile
└── bot/
    ├── main.py               # точка входа: роутеры, polling, lifecycle
    ├── middlewares.py        # метка последней активности
    ├── states.py             # FSM-состояния диалогов
    ├── utils.py              # форматирование + валидаторы ввода
    ├── db/
    │   ├── base.py           # Base, utcnow
    │   ├── models.py         # users, subscriptions, achievements
    │   └── session.py        # engine + фабрика сессий
    ├── fsm/
    │   └── redis_storage.py  # FSM-хранилище поверх Redis
    ├── keyboards/
    │   └── inline.py         # все inline-клавиатуры
    ├── handlers/
    │   ├── common.py         # /start, /help, меню, блокировка бота
    │   ├── create.py         # создание подписки (FSM)
    │   ├── subscriptions.py  # список/редактирование/пауза/удаление
    │   ├── admin.py          # /admin, /users, /delete_user, форвард
    │   └── achievements.py   # /achievements
    └── services/
        ├── coingecko.py      # клиент API: цены, Top-10, поиск тикера
        ├── redis_client.py   # единый клиент Redis + JSON-кэш
        ├── monitor.py        # движок проверки цен и отправки алертов
        ├── scheduler.py      # APScheduler
        ├── achievements.py   # логика достижений
        └── users.py          # регистрация/активность пользователей
```

## 🚀 Быстрый старт (Docker — рекомендуется)

```bash
# 1. Скопируйте переменные окружения и заполните BOT_TOKEN / ADMIN_ID
cp .env.example .env

# 2. Поднимите Postgres, Redis и бота
docker compose up -d --build

# 3. Логи бота
docker compose logs -f bot
```

Получить токен: [@BotFather](https://t.me/BotFather) → `/newbot`.
Узнать свой Telegram ID: [@userinfobot](https://t.me/userinfobot) → вписать в `ADMIN_ID`.

## 🖥 Локальный запуск (без Docker)

```bash
python -m venv .venv && . .venv/bin/activate      # Windows: .venv\Scripts\activate
pip install -r requirements.txt

# Нужны запущенные PostgreSQL и Redis, затем:
#   createdb cryptopulse
#   python -m bot.main
```

Таблицы создаются автоматически при старте (`Base.metadata.create_all`).

## 🧪 Тесты

В проекте четыре уровня проверок (нужен Python 3.11+; для двух последних —
запущенные `docker compose up -d db redis`):

| Команда | Что проверяет | Требования |
|---|---|---|
| `python smoke_test.py` | импорты, роутеры, FSM-хранилище, валидаторы, схема БД | без внешних сервисов |
| `python integration_test.py` | движок алертов, достижения, каскады (SQLite + заглушка Redis) | без внешних сервисов |
| `python postgres_test.py` | реальные PostgreSQL, Redis, CoinGecko: цены, FSM, каскады | `docker compose up -d db redis` |
| `python dialog_test.py` | сквозной диалог пользователя через диспетчер (мок Telegram API) | `docker compose up -d db redis` |

Плюс статический анализ: `python -m pyflakes bot config.py`.

## ⚙️ Переменные окружения

| Переменная | Назначение | По умолчанию |
|---|---|---|
| `BOT_TOKEN` | токен бота от @BotFather | — (обязательно) |
| `ADMIN_ID` | Telegram ID администратора | `0` |
| `DATABASE_URL` | `postgresql+asyncpg://user:pass@host:5432/cryptopulse` | localhost |
| `REDIS_URL` | `redis://localhost:6379` | localhost |
| `COINGECKO_API_URL` | базовый URL API | `https://api.coingecko.com/api/v3` |
| `PRICE_CACHE_TTL` | TTL кэша цен, сек | `30` |
| `CHECK_JOB_SECONDS` | период работы планировщика, сек | `30` |
| `MAX_SUBSCRIPTIONS` | лимит подписок на пользователя | `10` |
| `TIMEZONE_OFFSET_MINUTES` | смещение времени в сообщениях | `180` (UTC+3) |
| `LOG_LEVEL` | уровень логирования | `INFO` |

## 🧠 Как работает мониторинг

1. APScheduler раз в `CHECK_JOB_SECONDS` ищет подписки с `next_check_at <= now`.
2. Цены запрашиваются **одним** пакетным запросом `/simple/price` и кэшируются
   в Redis (`PRICE_CACHE_TTL`), чтобы не упираться в лимит бесплатного API.
3. Сравнение `current_price` ↔ `last_price` в PostgreSQL.
4. `|изменение| >= порога` → уведомление 📈🟢 / 📉🔴 с кнопкой «Открыть график».
5. `last_price` и `next_check_at` обновляются после каждой проверки.
6. `TelegramForbiddenError` → профиль пользователя удаляется каскадно.

## 🏆 Достижения

- 🎯 **Первый алерт** — получено первое уведомление
- 📊 **Аналитик** — 5 активных подписок
- 🔥 **Серия наблюдений** — 7 дней подряд активности (счётчик в Redis)
- 💎 **Трейдер** — 30 дней с момента регистрации

## 📌 Примечания

- CoinGecko (бесплатный) используется для MVP; для продакшена — CoinMarketCap с ключом.
- Mini App (dashboard с графиками) — этап 3, в эту версию не входит.
