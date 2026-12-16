# CryptoPulse 📈

Telegram-бот — трекер цен криптовалют с алертами. Пользователь создаёт **подписки**
на монеты (до 10), задаёт **порог изменения в %** и **период проверки** — бот сам
следит за рынком через CoinGecko API и присылает уведомление при движении цены.

## ✨ Возможности

| Модуль | Описание |
|---|---|
| Онбординг | `/start`, автологин, главное меню (inline-кнопки) |
| Создание подписки | Пошаговый FSM-диалог: тикер → порог → период → подтверждение |
| Мониторинг | GitHub Actions cron + CoinGecko, алерты 📈/📉 |
| Управление | `/subscriptions`: порог, период, пауза, удаление |
| Админка | `/admin`, `/users`, `/delete_user`, карточка по форварду сообщения |
| Геймификация | `/achievements`: 🎯 📊 🔥 💎 |
| Безопасность | Удаление профиля, если пользователь заблокировал бота |

## 🛠 Стек

Python 3.11+ · aiogram 3.x · PostgreSQL (SQLAlchemy 2.0 async + asyncpg) ·
Redis · CoinGecko API · GitHub Actions · Docker

## 📁 Структура проекта

```
CryptoPulse/
├── config.py                 # настройки из .env
├── requirements.txt
├── check_prices.py           # standalone-проверка цен для cron (GitHub Actions)
├── .github/workflows/
│   └── cron.yml              # расписание: каждые 5 минут
├── docker-compose.yml        # postgres + redis (для тестов)
├── Dockerfile
└── bot/
    ├── main.py               # сборка диспетчера + проверка подключений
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
        ├── achievements.py   # логика достижений
        └── users.py          # регистрация/активность пользователей
```

## 🚀 Быстрый старт (Docker — для разработки)

```bash
# 1. Скопируйте переменные окружения и заполните BOT_TOKEN / ADMIN_ID
cp .env.example .env

# 2. Поднимите PostgreSQL и Redis (нужны для тестов)
docker compose up -d

# 3. Проверка подключений (Redis + PostgreSQL, процесс завершается)
python -m bot.main
```

Получить токен: [@BotFather](https://t.me/BotFather) → `/newbot`.
Узнать свой Telegram ID: [@userinfobot](https://t.me/userinfobot) → вписать в `ADMIN_ID`.

Сам бот по расписанию работает в GitHub Actions — см. раздел
«⚡ Деплой через GitHub Actions».

## 🖥 Локальный запуск (без Docker)

```bash
python -m venv .venv && . .venv/bin/activate      # Windows: .venv\Scripts\activate
pip install -r requirements.txt

# Нужны запущенные PostgreSQL и Redis, затем:
#   createdb cryptopulse
#   python -m bot.main
```

Таблицы создаются автоматически при старте (`Base.metadata.create_all`).

## ⚡ Деплой через GitHub Actions

Сервер не нужен: бот не крутит long polling, а проверка цен и отправка
алертов выполняются standalone-скриптом `check_prices.py` по расписанию —
каждые 5 минут (`.github/workflows/cron.yml`, cron `*/5 * * * *`).
Каждый запуск: установка Python → `pip install -r requirements.txt` →
`python check_prices.py`, после чего воркер завершается.

**Настройка (один раз):**

1. GitHub → репозиторий → **Settings → Secrets and variables → Actions**
2. Кнопка **New repository secret**, добавить два секрета:
   - `BOT_TOKEN` — токен бота от @BotFather;
   - `DATABASE_URL` — URL внешней PostgreSQL (Supabase), например
     `postgresql://user:pass@host:5432/postgres` (схема `postgresql://`
     и `postgresql+asyncpg://` обрабатываются одинаково).
3. Вкладка **Actions** → выбить workflow → **Run workflow** (ручная проверка).

Дальше workflow сам сработает по расписанию; статус и логи каждого прогона
видны во вкладке Actions. Логи скрипта содержат найденные подписки,
полученные цены и отправленные алерты.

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

1. GitHub Actions каждые 5 минут запускает `check_prices.py`, который ищет
   подписки с `next_check_at <= now` в PostgreSQL (переменная `DATABASE_URL`).
2. Цены запрашиваются **одним** пакетным запросом `/simple/price`
   (лимит бесплатного API ~30 запросов/мин).
3. Сравнение `current_price` ↔ `last_price` в PostgreSQL.
4. `|изменение| >= порога` → уведомление 📈🟢 / 📉🔴 с кнопкой «Открыть график»
   через Telegram Bot API (`requests`, POST `/sendMessage`).
5. `last_price` и `next_check_at` обновляются после каждой проверки
   (при недоставке алерта `last_price` не трогается, чтобы не потерять
   срабатывание).
6. HTTP 403 → профиль пользователя удаляется каскадно.

## 🏆 Достижения

- 🎯 **Первый алерт** — получено первое уведомление
- 📊 **Аналитик** — 5 активных подписок
- 🔥 **Серия наблюдений** — 7 дней подряд активности (счётчик в Redis)
- 💎 **Трейдер** — 30 дней с момента регистрации

## 📌 Примечания

- CoinGecko (бесплатный) используется для MVP; для продакшена — CoinMarketCap с ключом.
- Mini App (dashboard с графиками) — этап 3, в эту версию не входит.
