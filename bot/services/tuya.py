"""Tuya cloud temperature/humidity sensors."""

from __future__ import annotations

import asyncio
import html
from dataclasses import dataclass

import tinytuya

from bot.config import Place

TEMP_CODES = ("va_temperature", "temp_current")
HUMIDITY_CODES = ("va_humidity", "humidity_value")


@dataclass(slots=True)
class Reading:
    name: str
    temperature: float | None = None
    humidity: int | None = None
    battery: str | None = None
    error: str | None = None

    def format(self) -> str:
        if self.error:
            return f"  {html.escape(self.name)}: ❌ {html.escape(self.error)}"
        temp = f"{self.temperature:.1f}°C" if self.temperature is not None else "—"
        hum = f"{self.humidity}%" if self.humidity is not None else "—"
        bat = f" · {self.battery}" if self.battery else ""
        return f"  {html.escape(self.name)}: 🌡 {temp} · 💧 {hum}{bat}"


def _battery(status: dict[str, object]) -> str | None:
    pct = status.get("battery_percentage")
    if isinstance(pct, int | float):
        return f"{'🪫' if pct <= 20 else '🔋'}{int(pct)}%"
    state = status.get("battery_state")
    if isinstance(state, str):
        return {"high": "🔋", "middle": "🔋½", "low": "🪫"}.get(state, state)
    return None


def parse_status(name: str, result: list[dict]) -> Reading:
    status = {item.get("code"): item.get("value") for item in result}
    reading = Reading(name)
    for code in TEMP_CODES:
        if isinstance(status.get(code), int | float):
            reading.temperature = status[code] / 10
            break
    for code in HUMIDITY_CODES:
        if isinstance(status.get(code), int | float):
            reading.humidity = int(status[code])
            break
    reading.battery = _battery(status)
    return reading


class TuyaClient:
    def __init__(self, access_id: str, access_secret: str, region: str) -> None:
        self._args = {"apiRegion": region, "apiKey": access_id, "apiSecret": access_secret}
        self._cloud: tinytuya.Cloud | None = None
        self.enabled = bool(access_id and access_secret)

    def _status_sync(self, device_id: str) -> list[dict]:
        if self._cloud is None:
            self._cloud = tinytuya.Cloud(**self._args)
        resp = self._cloud.getstatus(device_id)
        if not isinstance(resp, dict) or not resp.get("success"):
            msg = (resp or {}).get("msg") if isinstance(resp, dict) else resp
            raise RuntimeError(str(msg or "Tuya API error"))
        return resp["result"]

    async def read(self, device_id: str, name: str) -> Reading:
        try:
            result = await asyncio.to_thread(self._status_sync, device_id)
        except Exception as err:  # noqa: BLE001 - surface any cloud error in the message
            return Reading(name, error=str(err)[:120])
        return parse_status(name, result)

    async def read_places(self, places: list[Place]) -> list[tuple[Place, list[Reading]]]:
        out = []
        for place in places:
            if place.tuya:
                readings = await asyncio.gather(*(self.read(d.id, d.name) for d in place.tuya))
                out.append((place, list(readings)))
        return out


def format_readings(data: list[tuple[Place, list[Reading]]]) -> str:
    if not data:
        return "🌡 Датчики не налаштовані"
    lines = ["🏠 <b>Датчики</b>"]
    for place, readings in data:
        lines.append(f"<b>{html.escape(place.name)}</b>")
        lines.extend(r.format() for r in readings)
    return "\n".join(lines)
