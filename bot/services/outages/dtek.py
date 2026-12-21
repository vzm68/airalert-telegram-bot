"""DTEK Kyiv Regional Networks (Київська область).

dtek-krem.com.ua is behind an anti-bot wall, so we read the community mirror
https://github.com/Baskerville42/outage-data-ua which republishes DTEK's own JSON.

Hour cells: "yes" = power, "no" = outage the whole hour, "first"/"second" = outage
in the first/second half of the hour, "maybe"/"mfirst"/"msecond" = possible outage.
"""

from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo

from bot.services.http import Http
from bot.services.outages.base import DaySchedule, DayStatus, GroupSchedule, merge_slots

URL = "https://raw.githubusercontent.com/Baskerville42/outage-data-ua/main/data/kyiv-region.json"
DAY = 86400

# value -> list of (half index within the hour, possible)
CELL = {
    "no": [(0, False), (1, False)],
    "first": [(0, False)],
    "second": [(1, False)],
    "maybe": [(0, True), (1, True)],
    "mfirst": [(0, True)],
    "msecond": [(1, True)],
}


def parse_day(hours: dict[str, str] | None, ts: int, tz: ZoneInfo) -> DaySchedule | None:
    day = datetime.fromtimestamp(ts, tz).date()
    if hours is None:
        return DaySchedule(day, DayStatus.WAITING)
    slots = []
    for hour_str, value in hours.items():
        hour = int(hour_str) - 1  # "1" means 00:00-01:00
        for half, possible in CELL.get(value, []):
            start = hour * 60 + half * 30
            slots.append((start, start + 30, possible))
    return DaySchedule(day, DayStatus.APPLIES, merge_slots(slots))


def parse(data: dict, group: str, tz: ZoneInfo) -> GroupSchedule | None:
    fact = data.get("fact") or {}
    days: dict[str, dict] = fact.get("data") or {}
    today_ts = int(fact.get("today") or 0)
    key = group if group.startswith("GPV") else f"GPV{group}"
    if not today_ts or not days:
        return None
    today_raw = days.get(str(today_ts), {})
    if key not in today_raw and not any(key in d for d in days.values()):
        return None
    tomorrow_raw = days.get(str(today_ts + DAY), {})
    return GroupSchedule(
        "dtek-kyiv-region",
        group,
        parse_day(today_raw.get(key), today_ts, tz),
        parse_day(tomorrow_raw.get(key), today_ts + DAY, tz),
    )


class DtekKyivRegionProvider:
    name = "dtek-kyiv-region"

    def __init__(self, http: Http, tz: ZoneInfo) -> None:
        self.http = http
        self.tz = tz

    async def fetch(self, group: str) -> GroupSchedule | None:
        data = await self.http.get_json(URL, cache_ttl=300)
        return parse(data, group, self.tz)
