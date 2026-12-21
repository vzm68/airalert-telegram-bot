"""Morning digest: one message instead of five."""

from __future__ import annotations

import asyncio
import html
import logging
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta

from sqlalchemy import select

from bot.context import AppContext
from bot.db.models import AlertEvent
from bot.db.state import get_state
from bot.jobs.pinger import state_key as power_key
from bot.services.crypto import format_tickers
from bot.services.outages.service import format_place_schedule
from bot.services.tuya import format_readings
from bot.utils import human_duration

log = logging.getLogger(__name__)

WEEKDAYS = ["Понеділок", "Вівторок", "Середа", "Четвер", "П'ятниця", "Субота", "Неділя"]
MONTHS = [
    "січня",
    "лютого",
    "березня",
    "квітня",
    "травня",
    "червня",
    "липня",
    "серпня",
    "вересня",
    "жовтня",
    "листопада",
    "грудня",
]


async def weather_section(app: AppContext) -> str:
    return (await app.weather.today()).format()


async def currency_section(app: AppContext) -> str:
    return (await app.currency.rates()).format()


async def crypto_section(app: AppContext) -> str:
    return format_tickers(await app.crypto.tickers(app.config.crypto.symbols))


async def sensors_section(app: AppContext) -> str | None:
    if not app.tuya.enabled or not any(p.tuya for p in app.config.places):
        return None
    return format_readings(await app.tuya.read_places(app.config.places))


async def outages_section(app: AppContext) -> str | None:
    places = [p for p in app.config.places if p.outage]
    if not places:
        return None
    schedules = await asyncio.gather(*(app.outages.for_place(p) for p in places), return_exceptions=True)
    blocks = []
    for place, sch in zip(places, schedules, strict=True):
        if isinstance(sch, Exception):
            blocks.append(f"🔌 <b>{html.escape(place.name)}</b>: ❌ {html.escape(str(sch)[:100])}")
        else:
            # digest shows only today; tomorrow is usually not published by morning
            if sch is not None:
                sch.tomorrow = None
            blocks.append(format_place_schedule(place, sch))
    return "\n\n".join(blocks)


async def power_section(app: AppContext) -> str | None:
    places = [p for p in app.config.places if p.ip]
    if not places:
        return None
    now = datetime.now(UTC)
    lines = ["🌐 <b>Мережа зараз</b>"]
    async with app.sessionmaker() as session:
        for place in places:
            st = await get_state(session, power_key(place.id))
            if st is None:
                lines.append(f"❔ {html.escape(place.name)}: невідомо")
                continue
            dur = human_duration(now - datetime.fromisoformat(st["since"]))
            icon, word = ("⚡", "є") if st["online"] else ("🚫", "немає")
            lines.append(f"{icon} {html.escape(place.name)}: {word} ({dur})")
    return "\n".join(lines)


async def alerts_section(app: AppContext) -> str | None:
    if not app.alerts.enabled:
        return None
    now = datetime.now(UTC)
    since = now - timedelta(hours=12)
    async with app.sessionmaker() as session:
        rows = (
            await session.scalars(
                select(AlertEvent).where((AlertEvent.ended_at.is_(None)) | (AlertEvent.ended_at >= since))
            )
        ).all()
    if not rows:
        return "🕊 За ніч тривог не було"
    total = timedelta()
    active = []
    for ev in rows:
        start = max(_aware(ev.started_at), since)
        end = _aware(ev.ended_at) if ev.ended_at else now
        total += end - start
        if ev.ended_at is None:
            active.append(ev.region_name)
    text = f"🚨 За 12 год тривог: <b>{len(rows)}</b>, сумарно {human_duration(total)}"
    if active:
        text += "\n⚠️ Тривога триває: " + ", ".join(html.escape(n) for n in active)
    return text


def _aware(dt: datetime) -> datetime:
    return dt if dt.tzinfo else dt.replace(tzinfo=UTC)


SECTIONS: dict[str, Callable[[AppContext], Awaitable[str | None]]] = {
    "weather": weather_section,
    "alerts": alerts_section,
    "power": power_section,
    "outages": outages_section,
    "sensors": sensors_section,
    "currency": currency_section,
    "crypto": crypto_section,
}


async def build_digest(app: AppContext) -> str:
    now = datetime.now(app.config.tz)
    header = f"☀️ <b>Доброго ранку!</b>\n🗓 {WEEKDAYS[now.weekday()]}, {now.day} {MONTHS[now.month - 1]}"
    names = app.config.digest.sections
    results = await asyncio.gather(*(SECTIONS[n](app) for n in names), return_exceptions=True)
    blocks = [header]
    for name, res in zip(names, results, strict=True):
        if isinstance(res, Exception):
            log.warning("Digest section %s failed: %s", name, res)
            blocks.append(f"❌ {name}: недоступно")
        elif res:
            blocks.append(res)
    return "\n\n".join(blocks)


async def send_digest(app: AppContext) -> None:
    await app.notifier.broadcast(await build_digest(app), disable_web_page_preview=True)
