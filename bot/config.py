"""Configuration.

Secrets (tokens, keys) come from environment variables / `.env`.
Structure (places, cameras, regions, schedule) comes from `config.toml`.
"""

from __future__ import annotations

import tomllib
from datetime import time as dtime
from functools import cached_property
from pathlib import Path
from typing import Annotated, Literal
from zoneinfo import ZoneInfo

from pydantic import BaseModel, Field, field_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict


def _split_ints(value: object) -> object:
    if isinstance(value, str):
        return [int(part) for part in value.replace(" ", "").split(",") if part]
    if isinstance(value, int):
        return [value]
    return value


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    bot_token: str
    admins: Annotated[list[int], NoDecode] = Field(default_factory=list)
    chats: Annotated[list[int], NoDecode] = Field(default_factory=list)

    alerts_token: str = ""

    tuya_access_id: str = ""
    tuya_access_secret: str = ""
    tuya_region: str = "eu"

    discord_token: str = ""

    config_path: Path = Path("config.toml")
    database_url: str = "sqlite+aiosqlite:///data/bot.db"
    log_level: str = "INFO"

    _split = field_validator("admins", "chats", mode="before")(_split_ints)


# ---------------------------------------------------------------- config.toml


class WeatherConfig(BaseModel):
    name: str = "Київ"
    latitude: float = 50.4501
    longitude: float = 30.5234


class AlertRegion(BaseModel):
    uid: int
    name: str


class AlertsConfig(BaseModel):
    poll_seconds: int = Field(default=20, ge=10)
    regions: list[AlertRegion] = Field(default_factory=lambda: [AlertRegion(uid=31, name="м. Київ")])


class OutageConfig(BaseModel):
    provider: Literal["yasno-kyiv", "dtek-kyiv-region"]
    group: str


class TuyaDevice(BaseModel):
    id: str
    name: str


class Place(BaseModel):
    id: str
    name: str
    ip: str | None = None
    outage: OutageConfig | None = None
    tuya: list[TuyaDevice] = Field(default_factory=list)


class Camera(BaseModel):
    id: str
    name: str
    url: str


class DigestConfig(BaseModel):
    time: dtime = dtime(9, 0)
    sections: list[Literal["weather", "alerts", "power", "outages", "sensors", "currency", "crypto"]] = Field(
        default_factory=lambda: ["weather", "alerts", "power", "outages", "sensors", "currency", "crypto"]
    )


class PingerConfig(BaseModel):
    interval_seconds: int = Field(default=60, ge=15)
    # how many consecutive identical results are needed before reporting a change
    confirmations: int = Field(default=2, ge=1)


class OutagesConfig(BaseModel):
    check_minutes: int = Field(default=15, ge=5)
    notify_changes: bool = True


class CryptoConfig(BaseModel):
    symbols: list[str] = Field(default_factory=lambda: ["BTC", "ETH", "SOL", "XRP", "BNB", "DOGE"])


class EconomyConfig(BaseModel):
    # Ukrainian plural forms: 1 калет, 2 калети, 5 калетів
    currency: tuple[str, str, str] = ("калет", "калети", "калетів")
    emoji: str = "💩"  # shown after every amount and mention of the currency
    start_balance: int = Field(default=10, ge=0)
    # payout for daily places 1, 2, 3...
    daily_rewards: list[int] = Field(default_factory=lambda: [10, 5, 3])
    active_reward: int = Field(default=1, ge=0)  # everyone else who wrote anything
    # local time when yesterday's results are paid out
    rewards_time: dtime = dtime(0, 0)


class BankConfig(BaseModel):
    """Everything lost in games, fees and shop spending; pays game winnings, loans and interest on deposits."""

    # the bank starts with this much per member active in the last 7 days; below that it also gets
    # `daily_support` for everyone who wrote during the day, so it grows together with the group
    capital_per_member: int = Field(default=10, ge=0)
    min_capital: int = Field(default=50, ge=0)
    daily_support: int = Field(default=1, ge=0)

    interest: float = Field(default=0.2, gt=0)  # share of the loan paid on top of it
    # the debt is taken automatically when the balance covers it plus this share of the loan
    reserve: float = Field(default=0.2, ge=0)
    amounts: list[int] = Field(default_factory=lambda: [10, 25, 50, 100])  # loan and deposit buttons
    # how much a member may owe depends on the title: see TitleTier.loan
    max_share: float = Field(default=0.5, gt=0, le=1)  # one member takes at most this share of the bank
    loan_days: int = Field(default=7, ge=1)
    remind_times: list[dtime] = Field(default_factory=lambda: [dtime(12), dtime(19)])  # reminders for debtors
    overdue_penalty: int = Field(default=2, ge=0)  # reputation per day after that, never below 0
    # once a day, at a random moment, a share of the debtor's balance is taken towards the debt
    levy: float = Field(default=0.1, ge=0, le=1)  # 0 = off
    levy_overdue: float = Field(default=0.25, ge=0, le=1)
    levy_from: dtime = dtime(9, 0)
    levy_to: dtime = dtime(23, 0)
    deposit_weekly: float = Field(default=0.15, ge=0)  # interest for 7 days, added every night
    max_deposit: int = Field(default=300, ge=1)


class TitleTier(BaseModel):
    min: int  # lowest reputation for this title
    title: str
    loan: int | None = Field(default=None, ge=0)  # credit limit in the bank; not set = like the title below


def _default_titles() -> list[TitleTier]:
    tiers = [(0, "забродівший", 10), (1, "каловічок", 25), (6, "проходимець", 40), (11, "підручний", 60),
             (20, "порядочний", 100), (51, "активіст", 150), (101, "говядина", 200),
             (151, "смотрящій", 300)]  # fmt: skip
    return [TitleTier(min=m, title=t, loan=n) for m, t, n in tiers]


class ReputationConfig(BaseModel):
    positive: list[str] = Field(
        default_factory=lambda: [
            "👍",
            "❤️",
            "🔥",
            "👏",
            "💯",
            "❤",
            "🏆",
            "😍",
            "🤝",
            "⚡",
            "😁",
            "😂",
            "😅",
            "😨",
            "👀",
            "🥰",
            "🤣",
        ]
    )
    negative: list[str] = Field(default_factory=lambda: ["👎", "💩", "🤡", "🤮"])
    # how many reputation votes one member can give per day (0 = unlimited)
    daily_limit: int = Field(default=40, ge=0)
    # against boosting: this many votes for the same member within the window count, the rest are ignored
    burst_votes: int = Field(default=4, ge=0)  # 0 = off
    burst_minutes: int = Field(default=5, ge=1)
    # nightly rating for yesterday's messages: places 1, 2, 3..., then everyone else who wrote anything
    daily_rewards: list[int] = Field(default_factory=lambda: [10, 5, 3])
    active_reward: int = Field(default=1, ge=0)
    # silent members lose step x (days of silence in a row): -1, -2, -3...; 0 = no penalty
    silence_step: int = Field(default=1, ge=0)
    silence_max: int = Field(default=5, ge=0)  # largest penalty per day, 0 = unlimited
    # reputation below 0: this title, and no games, shop, transfers, giveaways, daily rewards or voting
    restricted_title: str = "опущений"
    titles: list[TitleTier] = Field(default_factory=_default_titles)


class AntispamConfig(BaseModel):
    """More than `max_light` GIFs / tiny texts within the window: a warning, and nothing is counted for a while."""

    max_light: int = Field(default=5, ge=0)  # 0 = off
    window_seconds: int = Field(default=60, ge=1)
    short_letters: int = Field(default=3, ge=0)  # a text of at most this many different letters is tiny
    ignore_minutes: int = Field(default=10, ge=1)


class SlotConfig(BaseModel):
    min_bet: int = Field(default=1, ge=1)
    max_bet: int = Field(default=50, ge=1)
    # multipliers of the bet (the bet itself is already taken): return-to-player ≈ 94%
    jackpot: int = 15  # 7️⃣7️⃣7️⃣
    triple: int = 3  # three identical symbols
    pair: int = 1  # two identical symbols: bet back
    spin_seconds: float = Field(default=3, ge=0)  # pause between spins (Telegram limits message edits)
    idle_seconds: int = Field(default=180, ge=10)  # an unused panel closes itself


class DuelConfig(BaseModel):
    min_bet: int = Field(default=1, ge=1)
    max_bet: int = Field(default=100, ge=1)
    fee: float = Field(default=0.1, ge=0, lt=1)  # share of the pot that goes to the bank
    timeout_seconds: int = Field(default=300, ge=30)


class LotteryConfig(BaseModel):
    ticket_price: int = Field(default=2, ge=1)
    max_tickets_per_day: int = Field(default=50, ge=1)
    # reminders to join, sent only when somebody has already bought tickets
    remind_times: list[dtime] = Field(default_factory=lambda: [dtime(10, 30), dtime(14), dtime(17, 30), dtime(21, 30)])
    fee: float = Field(default=0.1, ge=0, lt=1)  # share of the pot that goes to the bank


class RouletteConfig(BaseModel):
    betting_seconds: int = Field(default=60, ge=10)
    # a player who joins at the last moment leaves everybody at least this long to answer
    extend_seconds: int = Field(default=20, ge=0)
    chips: list[int] = Field(default_factory=lambda: [1, 5, 10, 25, 50], min_length=1)
    max_bet: int = Field(default=100, ge=1)  # per member per round, all bets together
    max_number_bet: int = Field(default=10, ge=1)  # a number pays 36x, so its limit keeps the economy sane


class BlackjackConfig(BaseModel):
    betting_seconds: int = Field(default=60, ge=10)
    extend_seconds: int = Field(default=20, ge=0)  # a new player leaves everybody at least this long to join
    turn_seconds: int = Field(default=40, ge=10)  # everybody plays at the same time
    think_seconds: int = Field(default=15, ge=0)  # at least this long after every move
    chips: list[int] = Field(default_factory=lambda: [1, 5, 10, 25, 50], min_length=1)
    max_bet: int = Field(default=100, ge=1)  # before doubling
    max_players: int = Field(default=7, ge=1, le=10)  # one deck is enough for 10


class CrashConfig(BaseModel):
    enabled: bool = True
    betting_seconds: int = Field(default=30, ge=10)
    extend_seconds: int = Field(default=10, ge=0)  # a new player leaves everybody at least this long to join
    step_seconds: float = Field(default=3, ge=0)  # between multipliers (Telegram limits message edits)
    chips: list[int] = Field(default_factory=lambda: [5, 10, 25], min_length=1)  # multiples of 5
    max_bet: int = Field(default=25, ge=5)  # per member per round
    edge: float = Field(default=0.05, ge=0, lt=1)  # the bank's advantage
    # all players together can't win more than this share of the bank in one round
    bank_share: float = Field(default=0.1, gt=0, le=1)


class MarketConfig(BaseModel):
    """«Біржа»: will the price of a coin be higher or lower."""

    enabled: bool = True
    symbols: list[str] = Field(default_factory=lambda: ["BTC", "ETH", "SOL", "DOGE"], min_length=1, max_length=6)
    payout: float = Field(default=1.9, gt=1, le=2)  # the stake × this for a right guess; 1.9 = the bank's edge is 5%
    # all open bets together can't win more than this share of the bank's own money (deposits don't count)
    bank_share: float = Field(default=0.5, gt=0, le=1)


class GamesConfig(BaseModel):
    slot: SlotConfig = Field(default_factory=SlotConfig)
    duel: DuelConfig = Field(default_factory=DuelConfig)
    lottery: LotteryConfig = Field(default_factory=LotteryConfig)
    roulette: RouletteConfig = Field(default_factory=RouletteConfig)
    blackjack: BlackjackConfig = Field(default_factory=BlackjackConfig)
    crash: CrashConfig = Field(default_factory=CrashConfig)


class GiveawayConfig(BaseModel):
    default_minutes: int = Field(default=30, ge=1)
    max_days: int = Field(default=7, ge=1)


class DailyTitlesConfig(BaseModel):
    price: int = Field(default=1, ge=0)  # paid to the bank by whoever starts a new title
    remove_price: int = Field(default=2, ge=0)  # paid by the holder to get rid of it
    max_per_user: int = Field(default=5, ge=1)  # new titles one member may start per day
    candidate_days: int = Field(default=7, ge=1)  # only members who wrote in the last N days can be picked
    max_length: int = Field(default=40, ge=3)
    summary: bool = True  # who got which titles, in the evening
    summary_time: dtime = dtime(23, 55)  # before midnight: then a new day begins


class DailyBonusConfig(BaseModel):
    """Given for the first counted message of the day."""

    min: int = Field(default=1, ge=0)  # random base bonus
    max: int = Field(default=3, ge=0)  # 0 = no daily bonus
    streak_step: int = Field(default=1, ge=0)  # +N for every consecutive day after the first
    streak_cap: int = Field(default=7, ge=0)  # streak bonus never exceeds this


class RemindersConfig(BaseModel):
    max_active: int = Field(default=20, ge=1)  # per member
    max_days: int = Field(default=60, ge=1)


class WheelConfig(BaseModel):
    """«Поле чудес»."""

    enabled: bool = True
    times: list[dtime] = Field(default_factory=lambda: [dtime(h) for h in range(9, 24)])  # new word
    reveal_minutes: int = Field(default=10, ge=1)  # a word of 7 letters fits into the hour
    # the board moves back to the bottom of the chat after this many messages; 0 = only with a new letter
    bump_messages: int = Field(default=20, ge=0)
    reward_per_letter: int = Field(default=1, ge=0)  # per letter still hidden when guessed
    # no letters are opened at night (guessing still works); quiet_from > quiet_to = across midnight
    quiet_from: dtime = dtime(0, 0)
    quiet_to: dtime = dtime(9, 0)
    min_length: int = Field(default=5, ge=3)
    max_length: int = Field(default=7, ge=3)
    # wrong guesses per member per word: None = as many as letters in the word, 0 = unlimited
    max_attempts: int | None = None


class BoxConfig(BaseModel):
    """A box with kalets from the bank, for whoever taps first."""

    per_day: int = Field(default=2, ge=0)  # at random moments between start and end; 0 = off
    min: int = Field(default=1, ge=1)
    max: int = Field(default=7, ge=1)
    start: dtime = dtime(9, 0)
    end: dtime = dtime(23, 0)


class DiscordConfig(BaseModel):
    guild_id: int | None = None  # server ID (Developer Mode → right click on the server → Copy Server ID)
    chat_id: int | None = None  # Telegram chat for notifications; empty = the first of CHATS
    cooldown_minutes: int = Field(default=5, ge=0)  # per member, for join and stream notifications
    notify_join: bool = True
    merge_joins: bool = True  # a join replaces the message about the previous one if it is the last in the chat
    notify_empty: bool = True  # everyone has left the voice channels
    notify_stream: bool = True


class SayConfig(BaseModel):
    """/say: a Telegram voice message is played in a Discord voice channel."""

    enabled: bool = True
    price: int = Field(default=3, ge=0)  # goes to the bank; given back if it could not be played
    max_seconds: int = Field(default=60, ge=1)
    cooldown_seconds: int = Field(default=120, ge=0)  # per member
    queue: int = Field(default=5, ge=1)  # voice messages waiting at once


class CleanupConfig(BaseModel):
    """Seconds after which the bot deletes its own messages from the group; 0 = never."""

    enabled: bool = True
    panels: int = Field(default=180, ge=0)  # bank, menu, shop: since the last tap
    tables: int = Field(default=300, ge=0)  # finished roulette and blackjack, slot
    answers: int = Field(default=300, ge=0)  # answers to /balance, /stats, /top..., together with the command
    errors: int = Field(default=60, ge=0)  # «❌ ...» and hints how to write a command


class AppConfig(BaseModel):
    timezone: str = "Europe/Kyiv"
    weather: WeatherConfig = Field(default_factory=WeatherConfig)
    alerts: AlertsConfig = Field(default_factory=AlertsConfig)
    pinger: PingerConfig = Field(default_factory=PingerConfig)
    outages: OutagesConfig = Field(default_factory=OutagesConfig)
    digest: DigestConfig = Field(default_factory=DigestConfig)
    crypto: CryptoConfig = Field(default_factory=CryptoConfig)
    economy: EconomyConfig = Field(default_factory=EconomyConfig)
    bank: BankConfig = Field(default_factory=BankConfig)
    reputation: ReputationConfig = Field(default_factory=ReputationConfig)
    antispam: AntispamConfig = Field(default_factory=AntispamConfig)
    games: GamesConfig = Field(default_factory=GamesConfig)
    giveaway: GiveawayConfig = Field(default_factory=GiveawayConfig)
    daily_titles: DailyTitlesConfig = Field(default_factory=DailyTitlesConfig)
    daily_bonus: DailyBonusConfig = Field(default_factory=DailyBonusConfig)
    reminders: RemindersConfig = Field(default_factory=RemindersConfig)
    wheel: WheelConfig = Field(default_factory=WheelConfig)
    box: BoxConfig = Field(default_factory=BoxConfig)
    discord: DiscordConfig = Field(default_factory=DiscordConfig)
    say: SayConfig = Field(default_factory=SayConfig)
    market: MarketConfig = Field(default_factory=MarketConfig)
    cleanup: CleanupConfig = Field(default_factory=CleanupConfig)
    places: list[Place] = Field(default_factory=list)
    cameras: list[Camera] = Field(default_factory=list)

    @cached_property
    def tz(self) -> ZoneInfo:
        return ZoneInfo(self.timezone)

    def camera(self, camera_id: str | None) -> Camera | None:
        if not self.cameras:
            return None
        if not camera_id:
            return self.cameras[0]
        return next((c for c in self.cameras if c.id.lower() == camera_id.lower()), None)


def load_app_config(path: Path) -> AppConfig:
    if not path.exists():
        return AppConfig()
    with path.open("rb") as fh:
        return AppConfig.model_validate(tomllib.load(fh))
