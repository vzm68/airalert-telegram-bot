from __future__ import annotations

import html
from datetime import datetime
from zoneinfo import ZoneInfo

from bot.config import Place
from bot.services.http import Http
from bot.services.outages.base import GroupSchedule, Interval
from bot.services.outages.dtek import DtekKyivRegionProvider
from bot.services.outages.yasno import YasnoProvider
from bot.utils import hhmm


class OutageService:
    def __init__(self, http: Http, tz: ZoneInfo) -> None:
        self.tz = tz
        self.providers = {
            "yasno-kyiv": YasnoProvider(http),
            "dtek-kyiv-region": DtekKyivRegionProvider(http, tz),
        }

    async def for_place(self, place: Place) -> GroupSchedule | None:
        if not place.outage:
            return None
        return await self.providers[place.outage.provider].fetch(place.outage.group)

    def now_minute(self) -> int:
        now = datetime.now(self.tz)
        return now.hour * 60 + now.minute

    def current_outage(self, schedule: GroupSchedule) -> Interval | None:
        if schedule.today is None:
            return None
        return schedule.today.interval_at(self.now_minute())

    def power_off_hint(self, schedule: GroupSchedule | None) -> str:
        """Hint for "power went off" messages."""
        if schedule is None:
            return ""
        interval = self.current_outage(schedule)
        if interval is None:
            return "\n⚠️ За графіком зараз відключення немає"
        end = interval.end
        if end >= 1440 and schedule.tomorrow:
            nxt = schedule.tomorrow.interval_at(0)
            if nxt:
                return f"\n🗓 За графіком світло мають дати завтра о {hhmm(nxt.end)}"
        return f"\n🗓 За графіком світло мають дати о {hhmm(end % 1440)}"

    def power_on_hint(self, schedule: GroupSchedule | None) -> str:
        """Hint for "power is back" messages: when is the next planned outage."""
        if schedule is None or schedule.today is None:
            return ""
        nxt = schedule.today.next_interval(self.now_minute())
        if nxt:
            return f"\n🗓 Наступне відключення за графіком: {nxt.format()}"
        if schedule.tomorrow and schedule.tomorrow.intervals:
            return f"\n🗓 Наступне відключення: завтра {schedule.tomorrow.intervals[0].format()}"
        return ""


def format_place_schedule(place: Place, schedule: GroupSchedule | None) -> str:
    group = place.outage.group if place.outage else "?"
    head = f"🔌 <b>{html.escape(place.name)}</b> · черга {html.escape(group)}"
    if schedule is None:
        return f"{head}\nнемає даних для цієї черги"
    lines = [head]
    if schedule.today:
        lines.append(f"Сьогодні: {schedule.today.format()}")
    if schedule.tomorrow:
        lines.append(f"Завтра: {schedule.tomorrow.format()}")
    return "\n".join(lines)
