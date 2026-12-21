"""Exchange rates: NBU official + Monobank buy/sell."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field

from bot.services.http import Http

NBU_URL = "https://bank.gov.ua/NBUStatService/v1/statdirectory/exchange"
MONO_URL = "https://api.monobank.ua/bank/currency"

CURRENCIES = {"USD": (840, "🇺🇸"), "EUR": (978, "🇪🇺")}
UAH = 980


@dataclass(slots=True)
class Rates:
    nbu: dict[str, float] = field(default_factory=dict)
    nbu_date: str = ""
    mono: dict[str, tuple[float, float]] = field(default_factory=dict)
    errors: list[str] = field(default_factory=list)

    def format(self) -> str:
        lines = ["💱 <b>Курси валют</b>"]
        for code, (_, flag) in CURRENCIES.items():
            parts = []
            if code in self.nbu:
                parts.append(f"НБУ <b>{self.nbu[code]:.2f}</b>")
            if code in self.mono:
                buy, sell = self.mono[code]
                parts.append(f"Моно {buy:.2f} / {sell:.2f}")
            lines.append(f"{flag} {code}: " + (" · ".join(parts) if parts else "немає даних"))
        if self.nbu_date:
            lines.append(f"<i>Курс НБУ на {self.nbu_date}</i>")
        return "\n".join(lines)


class CurrencyClient:
    def __init__(self, http: Http) -> None:
        self.http = http

    async def _nbu(self, rates: Rates) -> None:
        data = await self.http.get_json(NBU_URL, params={"json": ""}, cache_ttl=1800)
        for item in data:
            if item.get("cc") in CURRENCIES:
                rates.nbu[item["cc"]] = float(item["rate"])
                rates.nbu_date = item.get("exchangedate", "")

    async def _mono(self, rates: Rates) -> None:
        # Monobank allows ~1 request per 5 minutes for this endpoint -> cache.
        data = await self.http.get_json(MONO_URL, cache_ttl=300)
        by_code = {num: code for code, (num, _) in CURRENCIES.items()}
        for item in data:
            code = by_code.get(item.get("currencyCodeA"))
            if code and item.get("currencyCodeB") == UAH and "rateBuy" in item:
                rates.mono[code] = (float(item["rateBuy"]), float(item["rateSell"]))

    async def rates(self) -> Rates:
        rates = Rates()
        results = await asyncio.gather(self._nbu(rates), self._mono(rates), return_exceptions=True)
        for name, res in zip(("НБУ", "Monobank"), results, strict=True):
            if isinstance(res, Exception):
                rates.errors.append(f"{name}: {res}")
        if rates.errors and not rates.nbu and not rates.mono:
            raise RuntimeError("; ".join(rates.errors))
        return rates
