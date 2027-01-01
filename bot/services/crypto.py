"""Crypto prices from Binance public market data (no key, not geo-blocked mirror)."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import datetime

from bot.services.http import Http, HttpError

API = "https://data-api.binance.vision/api/v3"
URL = f"{API}/ticker/24hr"
SYMBOL_RE = re.compile(r"^[A-Z0-9]{2,10}$")


def price_text(price: float) -> str:
    text = f"{price:,.2f}" if price >= 1 else f"{price:.6f}".rstrip("0")
    return text.replace(",", " ")


@dataclass(slots=True)
class Ticker:
    symbol: str
    price: float
    change_pct: float

    def format(self) -> str:
        mark = "🟢" if self.change_pct >= 0 else "🔴"
        return f"<b>{self.symbol}</b> ${price_text(self.price)}  {mark} {self.change_pct:+.2f}%"


class CryptoClient:
    def __init__(self, http: Http) -> None:
        self.http = http

    @staticmethod
    def normalize(symbol: str) -> str | None:
        symbol = symbol.strip().upper().removesuffix("USDT")
        return symbol if SYMBOL_RE.match(symbol) else None

    async def tickers(self, symbols: list[str]) -> list[Ticker]:
        pairs = [f"{s}USDT" for s in symbols]
        data = await self.http.get_json(URL, params={"symbols": json.dumps(pairs, separators=(",", ":"))}, cache_ttl=60)
        by_pair = {item["symbol"]: item for item in data}
        result = []
        for symbol, pair in zip(symbols, pairs, strict=True):
            item = by_pair.get(pair)
            if item:
                result.append(Ticker(symbol, float(item["lastPrice"]), float(item["priceChangePercent"])))
        return result

    async def ticker(self, symbol: str) -> Ticker | None:
        try:
            found = await self.tickers([symbol])
        except HttpError as err:
            if "400" in str(err):  # unknown symbol
                return None
            raise
        return found[0] if found else None

    async def price(self, symbol: str) -> float:
        """Right now, past the cache."""
        return float((await self.http.get_json(f"{API}/ticker/price", params={"symbol": f"{symbol}USDT"}))["price"])

    async def price_at(self, symbol: str, moment: datetime) -> float | None:
        """Of the first trade at that moment or after it; None = there hasn't been any yet."""
        params = {"symbol": f"{symbol}USDT", "startTime": int(moment.timestamp() * 1000), "limit": 1}
        trades = await self.http.get_json(f"{API}/aggTrades", params=params)
        return float(trades[0]["p"]) if trades else None


def format_tickers(tickers: list[Ticker]) -> str:
    if not tickers:
        return "🪙 Немає даних по криптовалютах"
    return "🪙 <b>Крипта</b>\n" + "\n".join(t.format() for t in tickers)
