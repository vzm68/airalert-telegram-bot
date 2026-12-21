"""Watch outage schedules and announce published/changed ones."""

from __future__ import annotations

import logging

from bot.context import AppContext
from bot.db.state import get_state, set_state
from bot.services.outages import GroupSchedule
from bot.services.outages.base import DayStatus
from bot.services.outages.service import format_place_schedule

log = logging.getLogger(__name__)


def _by_day(schedule: GroupSchedule) -> dict[str, list]:
    days = [d for d in (schedule.today, schedule.tomorrow) if d is not None]
    return {d.day.isoformat(): d.signature()[1:] for d in days}


def has_meaningful_change(old: dict[str, list], new: dict[str, list]) -> bool:
    """A day's schedule changed, or a day not seen before got a published schedule.

    Day roll-over (yesterday disappears, "tomorrow" shows up as waiting) is not a change.
    """
    for day, sig in new.items():
        if day in old:
            if old[day] != sig:
                return True
        elif sig[0] == DayStatus.APPLIES.value:
            return True
    return False


async def check_outages(app: AppContext) -> None:
    for place in app.config.places:
        if not place.outage:
            continue
        component = f"Графіки ({place.outage.provider})"
        try:
            schedule = await app.outages.for_place(place)
        except Exception as err:  # noqa: BLE001
            await app.notifier.failure(component, err)
            continue
        await app.notifier.recovered(component)
        if schedule is None:
            log.warning("No schedule for %s group %s", place.id, place.outage.group)
            continue

        key = f"outage:{place.id}"
        new = _by_day(schedule)
        async with app.sessionmaker() as session:
            old = await get_state(session, key)
            await set_state(session, key, new)
            await session.commit()
        if old is not None and app.config.outages.notify_changes and has_meaningful_change(old, new):
            await app.notifier.broadcast("🔄 <b>Оновлено графік</b>\n" + format_place_schedule(place, schedule))
