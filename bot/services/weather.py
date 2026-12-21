"""Weather from Open-Meteo (no API key)."""

from __future__ import annotations

from dataclasses import dataclass

from bot.config import WeatherConfig
from bot.services.http import Http

URL = "https://api.open-meteo.com/v1/forecast"

# WMO weather codes -> (emoji, Ukrainian description)
WMO: dict[int, tuple[str, str]] = {
    0: ("☀️", "ясно"),
    1: ("🌤", "переважно ясно"),
    2: ("⛅️", "мінлива хмарність"),
    3: ("☁️", "хмарно"),
    45: ("🌫", "туман"),
    48: ("🌫", "туман з інеєм"),
    51: ("🌦", "легка мряка"),
    53: ("🌦", "мряка"),
    55: ("🌧", "сильна мряка"),
    56: ("🌧", "крижана мряка"),
    57: ("🌧", "сильна крижана мряка"),
    61: ("🌦", "невеликий дощ"),
    63: ("🌧", "дощ"),
    65: ("🌧", "злива"),
    66: ("🌧", "крижаний дощ"),
    67: ("🌧", "сильний крижаний дощ"),
    71: ("🌨", "невеликий сніг"),
    73: ("🌨", "сніг"),
    75: ("❄️", "сильний снігопад"),
    77: ("🌨", "снігова крупа"),
    80: ("🌦", "короткочасний дощ"),
    81: ("🌧", "зливи"),
    82: ("⛈", "сильні зливи"),
    85: ("🌨", "снігопади"),
    86: ("❄️", "сильні снігопади"),
    95: ("⛈", "гроза"),
    96: ("⛈", "гроза з градом"),
    99: ("⛈", "сильна гроза з градом"),
}


def describe(code: int) -> tuple[str, str]:
    return WMO.get(code, ("🌡", "—"))


@dataclass(slots=True)
class Weather:
    place: str
    now_temp: float
    now_feels: float
    now_code: int
    wind: float
    t_min: float
    t_max: float
    day_code: int
    precip_prob: int
    sunrise: str
    sunset: str

    def format(self) -> str:
        now_emoji, now_text = describe(self.now_code)
        day_emoji, day_text = describe(self.day_code)
        return (
            f"🌡 <b>Погода — {self.place}</b>\n"
            f"Зараз: {now_emoji} <b>{self.now_temp:+.0f}°</b> (відчувається {self.now_feels:+.0f}°), {now_text}\n"
            f"Сьогодні: {day_emoji} {self.t_min:+.0f}…{self.t_max:+.0f}°, {day_text}\n"
            f"Опади: {self.precip_prob}% · Вітер: {self.wind:.0f} м/с\n"
            f"🌅 {self.sunrise} · 🌇 {self.sunset}"
        )


class WeatherClient:
    def __init__(self, http: Http, cfg: WeatherConfig, timezone: str) -> None:
        self.http = http
        self.cfg = cfg
        self.timezone = timezone

    async def today(self) -> Weather:
        data = await self.http.get_json(
            URL,
            params={
                "latitude": self.cfg.latitude,
                "longitude": self.cfg.longitude,
                "current": "temperature_2m,apparent_temperature,weather_code,wind_speed_10m",
                "daily": "temperature_2m_max,temperature_2m_min,weather_code,"
                "precipitation_probability_max,sunrise,sunset",
                "wind_speed_unit": "ms",
                "timezone": self.timezone,
                "forecast_days": 1,
            },
            cache_ttl=600,
        )
        cur, day = data["current"], data["daily"]
        return Weather(
            place=self.cfg.name,
            now_temp=cur["temperature_2m"],
            now_feels=cur["apparent_temperature"],
            now_code=int(cur["weather_code"]),
            wind=cur["wind_speed_10m"],
            t_min=day["temperature_2m_min"][0],
            t_max=day["temperature_2m_max"][0],
            day_code=int(day["weather_code"][0]),
            precip_prob=int(day["precipitation_probability_max"][0] or 0),
            sunrise=day["sunrise"][0][-5:],
            sunset=day["sunset"][0][-5:],
        )
