"""Everything handlers and jobs need, created once at startup."""

from __future__ import annotations

from dataclasses import dataclass, field

from aiogram import Bot
from sqlalchemy.ext.asyncio import async_sessionmaker

from bot.config import AppConfig, Settings
from bot.notify import Notifier
from bot.services.alerts import AlertsClient
from bot.services.cleanup import Cleaner
from bot.services.crypto import CryptoClient
from bot.services.currency import CurrencyClient
from bot.services.discord_watch import DiscordBridge
from bot.services.http import Http
from bot.services.latest import LatestMessages
from bot.services.outages import OutageService
from bot.services.tuya import TuyaClient
from bot.services.weather import WeatherClient


@dataclass
class AppContext:
    settings: Settings
    config: AppConfig
    bot: Bot
    sessionmaker: async_sessionmaker
    http: Http
    notifier: Notifier
    alerts: AlertsClient = field(init=False)
    weather: WeatherClient = field(init=False)
    currency: CurrencyClient = field(init=False)
    crypto: CryptoClient = field(init=False)
    outages: OutageService = field(init=False)
    tuya: TuyaClient = field(init=False)
    cleaner: Cleaner = field(init=False)
    latest: LatestMessages = field(default_factory=LatestMessages)
    discord: DiscordBridge | None = None  # set in main() when DISCORD_TOKEN is configured

    def __post_init__(self) -> None:
        s, c = self.settings, self.config
        self.cleaner = Cleaner(c.cleanup, s.chats)
        self.alerts = AlertsClient(self.http, s.alerts_token)
        self.weather = WeatherClient(self.http, c.weather, c.timezone)
        self.currency = CurrencyClient(self.http)
        self.crypto = CryptoClient(self.http)
        self.outages = OutageService(self.http, c.tz)
        self.tuya = TuyaClient(s.tuya_access_id, s.tuya_access_secret, s.tuya_region)
