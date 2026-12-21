"""Ping places with a static IP and report power/internet changes."""

from __future__ import annotations

import asyncio
import html
import logging
from datetime import UTC, datetime

from bot.config import Place
from bot.context import AppContext
from bot.db.models import PowerEvent
from bot.db.state import get_state, set_state
from bot.services.pinger import ping
from bot.utils import human_duration

log = logging.getLogger(__name__)
COMPONENT = "Пінгер"


def state_key(place_id: str) -> str:
    return f"power:{place_id}"


async def check_power(app: AppContext) -> None:
    places = [p for p in app.config.places if p.ip]
    if not places:
        return
    try:
        results = await asyncio.gather(*(ping(p.ip) for p in places))
    except OSError as err:
        await app.notifier.failure(COMPONENT, err)
        return
    await app.notifier.recovered(COMPONENT)
    for place, online in zip(places, results, strict=True):
        await _apply(app, place, online)


async def _apply(app: AppContext, place: Place, online: bool) -> None:
    now = datetime.now(UTC)
    async with app.sessionmaker() as session:
        st = await get_state(session, state_key(place.id))
        if st is None:
            # first observation: remember silently
            await set_state(session, state_key(place.id), {"online": online, "since": now.isoformat(), "pending": 0})
            await session.commit()
            log.info("%s initial state: %s", place.id, "online" if online else "offline")
            return
        if online == st["online"]:
            if st.get("pending"):
                st = {**st, "pending": 0}
                await set_state(session, state_key(place.id), st)
                await session.commit()
            return
        pending = st.get("pending", 0) + 1
        if pending < app.config.pinger.confirmations:
            await set_state(session, state_key(place.id), {**st, "pending": pending})
            await session.commit()
            return
        since = datetime.fromisoformat(st["since"])
        await set_state(session, state_key(place.id), {"online": online, "since": now.isoformat(), "pending": 0})
        session.add(PowerEvent(place_id=place.id, online=online, at=now))
        await session.commit()

    duration = human_duration(now - since)
    schedule = None
    if place.outage:
        try:
            schedule = await app.outages.for_place(place)
        except Exception as err:  # noqa: BLE001 - hint is optional
            log.warning("No schedule hint for %s: %s", place.id, err)
    name = html.escape(place.name)
    if online:
        text = f"⚡ <b>{name}</b>: мережа є!\nНе було: {duration}{app.outages.power_on_hint(schedule)}"
    else:
        text = f"🚫 <b>{name}</b>: мережа зникла\nБула: {duration}{app.outages.power_off_hint(schedule)}"
    log.info("%s -> %s", place.id, "online" if online else "offline")
    await app.notifier.broadcast(text)
