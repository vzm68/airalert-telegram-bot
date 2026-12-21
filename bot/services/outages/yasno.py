"""YASNO (DTEK Kyiv Electric Networks) public outage API — city of Kyiv."""

from __future__ import annotations

from datetime import date, datetime

from bot.services.http import Http
from bot.services.outages.base import DaySchedule, DayStatus, GroupSchedule, merge_slots

URL = "https://app.yasno.ua/api/blackout-service/public/shutdowns/regions/{region}/dsos/{dso}/planned-outages"
KYIV_REGION, KYIV_DSO = 25, 902

STATUS_MAP = {
    "ScheduleApplies": DayStatus.APPLIES,
    "WaitingForSchedule": DayStatus.WAITING,
    "EmergencyShutdowns": DayStatus.EMERGENCY,
}


def parse_day(raw: dict | None) -> DaySchedule | None:
    if not raw:
        return None
    day = datetime.fromisoformat(raw["date"]).date() if raw.get("date") else date.today()
    status = STATUS_MAP.get(raw.get("status", ""), DayStatus.UNKNOWN)
    slots = [
        (int(s["start"]), int(s["end"]), "possible" in s.get("type", "").lower())
        for s in raw.get("slots", [])
        if s.get("type") != "NotPlanned"
    ]
    return DaySchedule(day, status, merge_slots(slots))


def parse(data: dict, group: str) -> GroupSchedule | None:
    raw = data.get(group)
    if raw is None:
        return None
    return GroupSchedule("yasno-kyiv", group, parse_day(raw.get("today")), parse_day(raw.get("tomorrow")))


class YasnoProvider:
    name = "yasno-kyiv"

    def __init__(self, http: Http) -> None:
        self.http = http

    async def fetch(self, group: str) -> GroupSchedule | None:
        data = await self.http.get_json(URL.format(region=KYIV_REGION, dso=KYIV_DSO), cache_ttl=300)
        return parse(data, group)
