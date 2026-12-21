"""alerts.in.ua client (IoT endpoint, one request per region)."""

from __future__ import annotations

from enum import StrEnum

from bot.services.http import Http, HttpError

BASE_URL = "https://api.alerts.in.ua/v1/iot/active_air_raid_alerts/{uid}.json"


class AlertStatus(StrEnum):
    ACTIVE = "A"  # air-raid alert in the whole region
    PARTIAL = "P"  # alert in part of the region (e.g. some hromadas of an oblast)
    NONE = "N"


class AlertsClient:
    def __init__(self, http: Http, token: str) -> None:
        self.http = http
        self.token = token

    @property
    def enabled(self) -> bool:
        return bool(self.token)

    async def status(self, uid: int) -> AlertStatus:
        data = await self.http.get_json(BASE_URL.format(uid=uid), params={"token": self.token})
        try:
            return AlertStatus(str(data).strip())
        except ValueError as err:
            raise HttpError(f"Unexpected alerts.in.ua response for uid={uid}: {data!r}") from err
