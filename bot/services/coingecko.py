"""Клиент CoinGecko API (бесплатный, без ключа).

Отвечает за:
* пакетное получение цен (/simple/price) с кэшем в Redis;
* Top-10 монет по капитализации (/coins/markets);
* поиск монеты по тикеру пользователя (/search).
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Any

import aiohttp

from config import settings
from bot.services.redis_client import cache_get_json, cache_set_json

log = logging.getLogger(__name__)

# Резервный список Top-10, если API недоступен (порядок по капитализации)
FALLBACK_TOP: tuple[tuple[str, str, str], ...] = (
    ("bitcoin", "BTC", "Bitcoin"),
    ("ethereum", "ETH", "Ethereum"),
    ("tether", "USDT", "Tether"),
    ("binancecoin", "BNB", "BNB"),
    ("solana", "SOL", "Solana"),
    ("ripple", "XRP", "XRP"),
    ("usd-coin", "USDC", "USDC"),
    ("staked-ether", "STETH", "Lido Staked Ether"),
    ("dogecoin", "DOGE", "Dogecoin"),
    ("cardano", "ADA", "Cardano"),
)

# Популярные монеты: символ (uppercase) -> (coin_id, название)
KNOWN_COINS: dict[str, tuple[str, str]] = {
    "BTC": ("bitcoin", "Bitcoin"),
    "ETH": ("ethereum", "Ethereum"),
    "USDT": ("tether", "Tether"),
    "BNB": ("binancecoin", "BNB"),
    "SOL": ("solana", "Solana"),
    "XRP": ("ripple", "XRP"),
    "USDC": ("usd-coin", "USDC"),
    "ADA": ("cardano", "Cardano"),
    "DOGE": ("dogecoin", "Dogecoin"),
    "TRX": ("tron", "TRON"),
    "AVAX": ("avalanche-2", "Avalanche"),
    "SHIB": ("shiba-inu", "Shiba Inu"),
    "DOT": ("polkadot", "Polkadot"),
    "LINK": ("chainlink", "Chainlink"),
    "MATIC": ("matic-network", "Polygon"),
    "POL": ("polygon-ecosystem-token", "Polygon Ecosystem Token"),
    "LTC": ("litecoin", "Litecoin"),
    "BCH": ("bitcoin-cash", "Bitcoin Cash"),
    "NEAR": ("near", "NEAR Protocol"),
    "ATOM": ("cosmos", "Cosmos"),
    "UNI": ("uniswap", "Uniswap"),
    "APT": ("aptos", "Aptos"),
    "ARB": ("arbitrum", "Arbitrum"),
    "OP": ("optimism", "Optimism"),
    "FIL": ("filecoin", "Filecoin"),
    "INJ": ("injective-protocol", "Injective"),
    "SUI": ("sui", "Sui"),
    "TON": ("the-open-network", "Toncoin"),
    "PEPE": ("pepe", "Pepe"),
    "XLM": ("stellar", "Stellar"),
}


@dataclass(frozen=True, slots=True)
class CoinInfo:
    """Упрощённое представление монеты из CoinGecko."""

    coin_id: str
    symbol: str  # уже в верхнем регистре: "BTC"
    name: str
    price_usd: Decimal | None = None


class CoinGeckoClient:
    """Асинхронный клиент API с простым кэшированием ответов."""

    def __init__(self) -> None:
        self._session: aiohttp.ClientSession | None = None

    # --- lifecycle ----------------------------------------------------------
    async def startup(self) -> None:
        """Создаёт HTTP-сессию с разумным таймаутом."""
        if self._session is None or self._session.closed:
            timeout = aiohttp.ClientTimeout(total=15)
            self._session = aiohttp.ClientSession(timeout=timeout)
            log.info("CoinGecko клиент запущен: %s", settings.coingecko_api_url)

    async def shutdown(self) -> None:
        """Закрывает HTTP-сессию."""
        if self._session is not None and not self._session.closed:
            await self._session.close()

    @property
    def session(self) -> aiohttp.ClientSession:
        if self._session is None or self._session.closed:
            raise RuntimeError("CoinGecko клиент не запущен — вызовите startup()")
        return self._session

    # --- generic request ----------------------------------------------------
    async def _get(self, path: str, params: dict[str, Any] | None = None) -> Any:
        """GET-запрос с одной повторной попыткой при 429/5xx."""
        url = f"{settings.coingecko_api_url}{path}"
        for attempt in (1, 2):
            try:
                async with self.session.get(url, params=params) as resp:
                    if resp.status == 429 or resp.status >= 500:
                        if attempt == 1:
                            await asyncio.sleep(1.5)
                            continue
                    resp.raise_for_status()
                    return await resp.json()
            except aiohttp.ClientError as exc:
                if attempt == 1:
                    await asyncio.sleep(1.5)
                    continue
                log.warning("CoinGecko ошибка запроса %s: %s", path, exc)
                raise
        return None

    # --- public API ---------------------------------------------------------
    async def get_prices(self, coin_ids: list[str]) -> dict[str, Decimal]:
        """Возвращает цены USD для списка монет, используя кэш Redis.

        Кэшируется каждый coin_id отдельно, чтобы повторные проверки
        не долбили бесплатный API (лимит ~30 req/min).
        """
        if not coin_ids:
            return {}

        unique = list(dict.fromkeys(coin_ids))
        prices: dict[str, Decimal] = {}
        missing: list[str] = []

        for coin_id in unique:
            cached = await cache_get_json(f"price:{coin_id}")
            if cached is not None:
                try:
                    prices[coin_id] = Decimal(str(cached))
                    continue
                except InvalidOperation:
                    pass
            missing.append(coin_id)

        if missing:
            data = await self._get(
                "/simple/price",
                {
                    "ids": ",".join(missing),
                    "vs_currencies": "usd",
                    "include_24hr_change": "false",
                },
            ) or {}
            for coin_id in missing:
                raw = data.get(coin_id, {}).get("usd")
                if raw is None:
                    continue
                try:
                    price = Decimal(str(raw))
                except InvalidOperation:
                    continue
                prices[coin_id] = price
                await cache_set_json(
                    f"price:{coin_id}", str(price), settings.price_cache_ttl
                )

        return prices

    async def get_top_coins(self, limit: int = 10) -> list[CoinInfo]:
        """Top-N монет по капитализации (кэш 10 минут + fallback-список)."""
        cache_key = f"top:{limit}"
        cached = await cache_get_json(cache_key)
        if isinstance(cached, list):
            return [
                CoinInfo(coin_id=i["id"], symbol=i["symbol"], name=i["name"])
                for i in cached
            ]

        try:
            data = await self._get(
                "/coins/markets",
                {
                    "vs_currency": "usd",
                    "order": "market_cap_desc",
                    "per_page": limit,
                    "page": 1,
                },
            )
            coins = [
                CoinInfo(
                    coin_id=item["id"],
                    symbol=str(item["symbol"]).upper(),
                    name=str(item["name"]),
                )
                for item in data
            ]
            if coins:
                await cache_set_json(
                    cache_key,
                    [{"id": c.coin_id, "symbol": c.symbol, "name": c.name} for c in coins],
                    600,
                )
                return coins
        except (aiohttp.ClientError, TypeError, KeyError) as exc:
            log.warning("Не удалось получить Top-%s: %s", limit, exc)

        return [
            CoinInfo(coin_id=i, symbol=s, name=n) for i, s, n in FALLBACK_TOP[:limit]
        ]

    async def resolve_ticker(self, query: str) -> CoinInfo | None:
        """Превращает введённый пользователем тикер в монету CoinGecko.

        Порядок: локальный словарь популярных -> /search -> точное совпадение.
        """
        symbol = query.strip().upper().lstrip("$")
        if not symbol:
            return None

        # 1. Известный монетный словарь (мгновенно и без запроса)
        if symbol in KNOWN_COINS:
            coin_id, name = KNOWN_COINS[symbol]
            return CoinInfo(coin_id=coin_id, symbol=symbol, name=name)

        # 2. Поиск по API (кэш 10 минут)
        cache_key = f"search:{symbol.lower()}"
        cached = await cache_get_json(cache_key)
        if isinstance(cached, dict):
            return CoinInfo(
                coin_id=cached["id"],
                symbol=cached["symbol"],
                name=cached["name"],
            )

        try:
            data = await self._get("/search", {"query": symbol})
        except aiohttp.ClientError:
            return None

        coins = (data or {}).get("coins") or []
        if not coins:
            await cache_set_json(cache_key, {}, 600)  # не долбим API по пустым запросам
            return None

        # Предпочитаем точное совпадение символа, иначе первый результат
        exact = next(
            (c for c in coins if str(c.get("symbol", "")).upper() == symbol), coins[0]
        )
        result = CoinInfo(
            coin_id=str(exact["id"]),
            symbol=str(exact.get("symbol", symbol)).upper(),
            name=str(exact.get("name", symbol)),
        )
        await cache_set_json(
            cache_key,
            {"id": result.coin_id, "symbol": result.symbol, "name": result.name},
            600,
        )
        return result


# Единый экземпляр клиента на процесс
coingecko = CoinGeckoClient()
