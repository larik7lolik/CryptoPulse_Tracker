#!/usr/bin/env python3
"""Проверка цен и отправка алертов (standalone, для GitHub Actions cron).

Скрипт не зависит от aiogram и от бота как сервиса:
* читает активные подписки из внешней PostgreSQL (Supabase) по DATABASE_URL;
* запрашивает текущие цены у CoinGecko одним пакетным запросом;
* сравнивает цену с last_price и при |изменение| >= порога шлёт алерт
  в Telegram напрямую через Bot API (requests, POST /sendMessage);
* обновляет last_price и next_check_at, при необходимости выдаёт
  достижение «Первый алерт».

Запуск:  python check_prices.py
Переменные: BOT_TOKEN, DATABASE_URL (обязательные),
            COINGECKO_API_URL, TIMEZONE_OFFSET_MINUTES (необязательные).
"""

from __future__ import annotations

import asyncio
import html
import logging
import os
import sys
import time
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import asyncpg
import requests

# --- настройки из переменных окружения --------------------------------------

BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()
DATABASE_URL = os.getenv("DATABASE_URL", "").strip()
COINGECKO_API_URL = os.getenv(
    "COINGECKO_API_URL", "https://api.coingecko.com/api/v3"
).rstrip("/")
TIMEZONE_OFFSET_MINUTES = int(os.getenv("TIMEZONE_OFFSET_MINUTES", "180"))
TELEGRAM_API = "https://api.telegram.org"
HTTP_TIMEOUT = 20  # сек

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)-8s | %(message)s",
    datefmt="%d.%m.%Y %H:%M:%S",
    stream=sys.stdout,
)
log = logging.getLogger("check_prices")

# Схема БД — дублирует bot/db/models.py, создаётся при первом запуске на пустой
# базе (Supabase). На существующей базе всё уже есть, IF NOT EXISTS — no-op.
SCHEMA_DDL = """
CREATE TABLE IF NOT EXISTS users (
    id              BIGINT PRIMARY KEY,
    username        VARCHAR(64),
    first_name      VARCHAR(128),
    region          VARCHAR(64),
    is_admin        BOOLEAN NOT NULL DEFAULT false,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    last_active_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS subscriptions (
    id                    UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id               BIGINT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    ticker                VARCHAR(20) NOT NULL,
    coin_id               VARCHAR(64) NOT NULL,
    coin_name             VARCHAR(128) NOT NULL,
    threshold_percent     NUMERIC(10, 4) NOT NULL,
    check_interval_minutes INTEGER NOT NULL,
    is_active             BOOLEAN NOT NULL DEFAULT true,
    last_price            NUMERIC(24, 10),
    created_at            TIMESTAMPTZ NOT NULL DEFAULT now(),
    next_check_at         TIMESTAMPTZ NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_subscriptions_due
    ON subscriptions (is_active, next_check_at);

CREATE TABLE IF NOT EXISTS achievements (
    id               UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id          BIGINT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    achievement_type VARCHAR(48) NOT NULL,
    unlocked_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    details          TEXT,
    CONSTRAINT uq_user_achievement UNIQUE (user_id, achievement_type)
);
"""

# Просроченные подписки: активные и с подошедшим сроком проверки
DUE_SUBS_SQL = """
SELECT id, user_id, ticker, coin_id, threshold_percent,
       last_price, check_interval_minutes
FROM subscriptions
WHERE is_active AND next_check_at <= now()
"""

UPDATE_SUB_SQL = """
UPDATE subscriptions
SET last_price = $1, next_check_at = $2
WHERE id = $3
"""

# Идемпотентно: уникальный индекс (user_id, achievement_type) не даёт
# выдать достижение дважды
UNLOCK_ACHIEVEMENT_SQL = """
INSERT INTO achievements (user_id, achievement_type, details)
VALUES ($1, 'first_alert', $2)
ON CONFLICT (user_id, achievement_type) DO NOTHING
RETURNING id
"""

DELETE_USER_SQL = "DELETE FROM users WHERE id = $1"


# --- форматирование (дублирует bot/utils.py, чтобы скрипт был standalone) ---

def format_price(value: Decimal | float | None) -> str:
    """$67,450.12 — группировка разрядов, 2-8 знаков."""
    if value is None:
        return "н/д"
    number = float(value)
    if number >= 1:
        text = f"{number:,.2f}"
    elif number >= 0.01:
        text = f"{number:,.4f}"
    else:
        text = f"{number:.10f}".rstrip("0")
    return f"${text}"


def format_percent(value: Decimal | float, with_sign: bool = True) -> str:
    """+0.08% / -1.20%."""
    number = float(value)
    sign = "+" if with_sign and number >= 0 else ""
    return f"{sign}{number:.2f}%"


def format_threshold(value: Decimal | float) -> str:
    """Порог без лишних нулей: 0.50 -> '0.5'."""
    number = float(value)
    text = f"{number:.2f}".rstrip("0").rstrip(".")
    return text or "0"


def format_dt_local(utc_value: datetime) -> str:
    """Дата/время в поясе пользователя (TIMEZONE_OFFSET_MINUTES, UTC+3)."""
    local = utc_value + timedelta(minutes=TIMEZONE_OFFSET_MINUTES)
    return local.strftime("%d.%m.%Y %H:%M")


# --- HTTP: CoinGecko и Telegram ---------------------------------------------

def fetch_prices(coin_ids: list[str]) -> dict[str, Decimal]:
    """Один пакетный запрос цен USD (лимит бесплатного API ~30 req/min)."""
    url = f"{COINGECKO_API_URL}/simple/price"
    params = {"ids": ",".join(coin_ids), "vs_currencies": "usd"}
    last_error: Exception | None = None
    for attempt in (1, 2):
        try:
            resp = requests.get(url, params=params, timeout=HTTP_TIMEOUT)
            if resp.status_code == 429 or resp.status_code >= 500:
                last_error = RuntimeError(f"HTTP {resp.status_code}")
                time.sleep(2)
                continue
            resp.raise_for_status()
            data = resp.json()
            prices: dict[str, Decimal] = {}
            for coin_id in coin_ids:
                raw = (data.get(coin_id) or {}).get("usd")
                if raw is not None:
                    try:
                        prices[coin_id] = Decimal(str(raw))
                    except Exception:  # noqa: BLE001 — битое значение пропускаем
                        continue
            return prices
        except requests.RequestException as exc:
            last_error = exc
            time.sleep(2)
    raise RuntimeError(f"CoinGecko недоступен: {last_error}")


def send_telegram(chat_id: int, text: str, button_url: str | None = None) -> str:
    """POST /sendMessage. Возвращает 'ok' | 'blocked' | 'error'."""
    payload: dict = {
        "chat_id": chat_id,
        "text": text,
        "parse_mode": "HTML",
    }
    if button_url:
        payload["reply_markup"] = {
            "inline_keyboard": [[{"text": "🔗 Открыть график", "url": button_url}]]
        }
    url = f"{TELEGRAM_API}/bot{BOT_TOKEN}/sendMessage"
    for attempt in (1, 2):
        try:
            resp = requests.post(url, json=payload, timeout=HTTP_TIMEOUT)
        except requests.RequestException as exc:
            log.warning("Telegram недоступен (попытка %s): %s", attempt, exc)
            if attempt == 1:
                time.sleep(2)
                continue
            return "error"

        if resp.ok:
            return "ok"

        try:
            body = resp.json()
        except ValueError:
            body = {}

        if resp.status_code == 403:
            # Пользователь заблокировал бота (ТЗ, п.5) — профиль удаляется
            return "blocked"
        if resp.status_code == 429 and attempt == 1:
            retry_after = int(body.get("parameters", {}).get("retry_after", 3))
            log.info("Telegram rate limit, жду %s сек", retry_after)
            time.sleep(retry_after + 1)
            continue
        log.warning(
            "sendMessage не доставлен chat=%s: HTTP %s %s",
            chat_id, resp.status_code, body.get("description", ""),
        )
        return "error"
    return "error"


# --- основная логика ---------------------------------------------------------

async def ensure_schema(conn: asyncpg.Connection) -> None:
    """Создаёт таблицы на пустой базе (Supabase) — на существующей no-op."""
    await conn.execute(SCHEMA_DDL)


async def process_subscription(
    conn: asyncpg.Connection, sub: asyncpg.Record, prices: dict[str, Decimal]
) -> None:
    """Сравнение цены с last_price, алерт при достижении порога, запись в БД."""
    now = datetime.now(timezone.utc)
    price = prices.get(sub["coin_id"])
    previous = sub["last_price"]
    next_check = now + timedelta(minutes=sub["check_interval_minutes"])

    # Нет цены от API — просто переносим проверку, last_price не трогаем
    if price is None:
        await conn.execute(UPDATE_SUB_SQL, previous, next_check, sub["id"])
        return

    # Первая проверка: базовой ценой становится текущая, алерта нет
    if previous is None or previous == 0:
        await conn.execute(UPDATE_SUB_SQL, price, next_check, sub["id"])
        return

    change = (price - previous) / previous * Decimal("100")
    threshold = sub["threshold_percent"]

    # Порог не достигнут — только обновляем цену и срок следующей проверки
    if abs(change) < threshold:
        await conn.execute(UPDATE_SUB_SQL, price, next_check, sub["id"])
        return

    growing = change >= 0
    emoji = "📈 🟢" if growing else "📉 🔴"
    verb = "растёт!" if growing else "падает!"
    ticker = html.escape(str(sub["ticker"]))

    text = (
        f"{emoji} <b>{ticker} {verb}</b>\n\n"
        f"Текущая цена: <code>{format_price(price)}</code>\n"
        f"Изменение: <b>{format_percent(change)}</b> "
        f"(порог: {format_percent(threshold, with_sign=False)})\n"
        f"Время: {format_dt_local(now)}"
    )
    graph_url = f"https://www.coingecko.com/en/coins/{sub['coin_id']}"

    status = send_telegram(sub["user_id"], text, button_url=graph_url)
    if status == "blocked":
        log.info("Пользователь %s заблокировал бота — удаляю профиль", sub["user_id"])
        await conn.execute(DELETE_USER_SQL, sub["user_id"])
        return
    if status != "ok":
        # Алерт не доставлен — last_price не обновляем, чтобы не потерять срабатывание
        return

    await conn.execute(UPDATE_SUB_SQL, price, next_check, sub["id"])

    # Геймификация: «Первый алерт» при первом срабатывании
    details = f"{sub['ticker']}: {format_percent(change)}"
    row = await conn.fetchrow(UNLOCK_ACHIEVEMENT_SQL, sub["user_id"], details)
    if row is not None:
        achievement_text = (
            "🏆 Достижение разблокировано: 🎯 <b>Первый алерт</b>\n"
            "<i>Получено первое уведомление о изменении цены</i>"
        )
        if send_telegram(sub["user_id"], achievement_text) != "ok":
            log.warning("Не удалось отправить достижение user=%s", sub["user_id"])
    log.info(
        "Алерт отправлен: user=%s %s %s -> %s (%s)",
        sub["user_id"], sub["ticker"], format_price(previous),
        format_price(price), format_percent(change),
    )


async def main() -> int:
    if not BOT_TOKEN or not DATABASE_URL:
        log.error("Не заданы BOT_TOKEN или DATABASE_URL")
        return 1

    # Supabase отдаёт postgresql://..., asyncpg ждёт именно такую схему.
    # Параметр ssl вытаскиваем из query-строки: asyncpg принимает его
    # только аргументом connect(), в DSN он даёт ошибку.
    dsn = DATABASE_URL.replace("postgresql+asyncpg://", "postgresql://", 1)
    ssl_mode: str | None = None
    if "?" in dsn:
        dsn, _, query = dsn.partition("?")
        params = dict(
            part.split("=", 1) for part in query.split("&") if "=" in part
        )
        ssl_mode = params.get("ssl") or params.get("sslmode")

    conn = await asyncpg.connect(dsn, timeout=HTTP_TIMEOUT, ssl=ssl_mode)
    try:
        await ensure_schema(conn)

        subs = await conn.fetch(DUE_SUBS_SQL)
        if not subs:
            log.info("Просроченных подписок нет")
            return 0
        log.info("Проверяю подписок: %s", len(subs))

        coin_ids = list(dict.fromkeys(sub["coin_id"] for sub in subs))
        try:
            prices = fetch_prices(coin_ids)
        except RuntimeError as exc:
            log.error("%s — проверка прервана", exc)
            return 1
        log.info("Получено цен: %s из %s", len(prices), len(coin_ids))

        for sub in subs:
            try:
                await process_subscription(conn, sub, prices)
            except Exception as exc:  # noqa: BLE001 — одна подписка не роняет остальные
                log.warning("Ошибка обработки подписки %s: %s", sub["id"], exc)
        await conn.commit()
    finally:
        await conn.close()

    log.info("Готово")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(asyncio.run(main()))
    except KeyboardInterrupt:
        sys.exit(130)
    except Exception as exc:  # noqa: BLE001 — фатальная ошибка, но с понятным логом
        log.exception("Фатальная ошибка: %s", exc)
        sys.exit(1)
