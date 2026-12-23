"""Discord server presence: who is online / in voice, and voice notifications for Telegram.

`DiscordBridge` runs a discord.py client inside the bot's event loop. The parts that decide what to
show and when to notify (`Snapshot`, `VoiceEvents`) are plain Python so they can be tested.
"""

from __future__ import annotations

import asyncio
import html
import logging
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from itertools import chain, repeat

from bot.config import DiscordConfig

log = logging.getLogger(__name__)

RETRY_DELAYS = (10, 30, 60, 300)  # seconds; the last one repeats


@dataclass
class VoiceMember:
    name: str
    muted: bool = False
    deafened: bool = False
    streaming: bool = False


@dataclass
class VoiceRoom:
    name: str
    members: list[VoiceMember] = field(default_factory=list)


@dataclass
class OnlineMember:
    name: str
    status: str = "online"  # online / idle / dnd
    activity: str | None = None


@dataclass
class Snapshot:
    guild: str
    voice: list[VoiceRoom] = field(default_factory=list)
    online: list[OnlineMember] = field(default_factory=list)  # not counting members in voice

    @property
    def total(self) -> int:
        return len(self.online) + sum(len(r.members) for r in self.voice)

    def format(self) -> str:
        e = html.escape
        blocks = [f"🎮 <b>Discord · {e(self.guild)}</b> — онлайн: {self.total}"]
        rooms = []
        for room in self.voice:
            names = []
            for m in room.members:
                flags = ("📺" if m.streaming else "") + ("🎧" if m.deafened else "🔇" if m.muted else "")
                names.append(e(m.name) + (f" {flags}" if flags else ""))
            rooms.append(f"🔊 <b>{e(room.name)}</b>: {', '.join(names)}")
        if rooms:
            blocks.append("\n".join(rooms))
        for status, label in (("online", "🟢 Онлайн"), ("idle", "🌙 Відійшли"), ("dnd", "⛔️ Не турбувати")):
            members = [m for m in self.online if m.status == status]
            if members:
                names = [e(m.name) + (f" ({e(m.activity)})" if m.activity else "") for m in members]
                blocks.append(f"<b>{label}</b>: {', '.join(names)}")
        if self.total == 0:
            blocks.append("😴 Нікого немає")
        return "\n\n".join(blocks)


class VoiceEvents:
    """Decides which voice events become Telegram messages (with a per-member cooldown)."""

    def __init__(self, cfg: DiscordConfig, clock: Callable[[], float] = time.monotonic) -> None:
        self.cfg = cfg
        self.clock = clock
        self._last: dict[tuple[str, int], float] = {}
        # "everyone left" is only worth saying after a join we announced
        self.session_announced = False

    def _ready(self, kind: str, member_id: int) -> bool:
        now = self.clock()
        last = self._last.get((kind, member_id))
        if last is not None and now - last < self.cfg.cooldown_minutes * 60:
            return False
        self._last[(kind, member_id)] = now
        return True

    def joined(
        self, member_id: int, name: str, channel: str, others: list[str], muted: bool = False, deafened: bool = False
    ) -> str | None:
        if not self.cfg.notify_join or not self._ready("join", member_id):
            return None
        self.session_announced = True
        text = f"🔊 <b>{html.escape(name)}</b> заходить у «{html.escape(channel)}»"
        if deafened:
            text += " 🎧 без звуку"
        elif muted:
            text += " 🔇 без мікрофона"
        if others:
            text += "\n\nТам уже:\n" + "\n".join(f"• {html.escape(o)}" for o in others)
        return text

    def left(self, in_voice_after: int) -> str | None:
        if in_voice_after > 0 or not self.session_announced:
            return None
        self.session_announced = False
        return "🔇 У голосових Discord нікого не лишилось 🥺" if self.cfg.notify_empty else None

    def stream(self, member_id: int, name: str, channel: str, activity: str | None) -> str | None:
        if not self.cfg.notify_stream or not self._ready("stream", member_id):
            return None
        text = f"📺 <b>{html.escape(name)}</b> стрімить у «{html.escape(channel)}»"
        if activity:
            text += f": {html.escape(activity)}"
        return text


class DiscordBridge:
    def __init__(self, token: str, cfg: DiscordConfig, send: Callable[[str], Awaitable[None]]) -> None:
        import discord  # imported lazily: tests and Discord-less setups don't need a client

        self._discord = discord
        # we only watch voice channels, never join them: skip the "voice will NOT be supported" warnings
        discord.VoiceClient.warn_nacl = discord.VoiceClient.warn_dave = False
        self.token = token
        self.cfg = cfg
        self.send = send
        self.events = VoiceEvents(cfg)
        intents = discord.Intents.none()
        intents.guilds = True
        intents.members = True
        intents.presences = True
        intents.voice_states = True
        self.client = discord.Client(intents=intents)
        self.client.event(self.on_ready)
        self.client.event(self.on_voice_state_update)
        self._task: asyncio.Task | None = None
        self.error: str | None = None

    # ------------------------------------------------------------------ helpers

    def guild(self):
        if not self.client.is_ready():
            return None
        if self.cfg.guild_id:
            return self.client.get_guild(self.cfg.guild_id)
        return self.client.guilds[0] if self.client.guilds else None

    def _activity(self, member) -> str | None:
        for act in member.activities:
            if act.type == self._discord.ActivityType.playing and act.name:
                return f"🎮 {act.name}"
            if act.type == self._discord.ActivityType.streaming and act.name:
                return f"📺 {act.name}"
            if act.type == self._discord.ActivityType.listening and act.name:
                return f"🎵 {act.name}"
        return None

    def _voice_channels(self, guild) -> list:
        return [c for c in (*guild.voice_channels, *guild.stage_channels) if c != guild.afk_channel]

    def _humans_in_voice(self, guild) -> int:
        return sum(1 for c in self._voice_channels(guild) for m in c.members if not m.bot)

    def _in_voice(self, state, guild) -> bool:
        return state is not None and state.channel is not None and state.channel != guild.afk_channel

    def snapshot(self) -> Snapshot | None:
        guild = self.guild()
        if guild is None:
            return None
        snap = Snapshot(guild=guild.name)
        in_voice: set[int] = set()
        for channel in sorted(self._voice_channels(guild), key=lambda c: c.position):
            humans = [m for m in channel.members if not m.bot]  # bots are not interesting
            if not humans:
                continue
            room = VoiceRoom(channel.name)
            for m in humans:
                v = m.voice
                in_voice.add(m.id)
                room.members.append(
                    VoiceMember(
                        m.display_name,
                        muted=bool(v and (v.self_mute or v.mute)),
                        deafened=bool(v and (v.self_deaf or v.deaf)),
                        streaming=bool(v and v.self_stream),
                    )
                )
            snap.voice.append(room)
        for m in sorted(guild.members, key=lambda m: m.display_name.lower()):
            status = str(m.status)
            if m.bot or m.id in in_voice or status not in ("online", "idle", "dnd"):
                continue
            snap.online.append(OnlineMember(m.display_name, status, self._activity(m)))
        return snap

    async def _notify(self, text: str | None) -> None:
        if text:
            try:
                await self.send(text)
            except Exception:  # noqa: BLE001
                log.exception("Failed to forward a Discord event")

    # ------------------------------------------------------------------ events

    async def on_ready(self) -> None:
        guild = self.guild()
        if guild is None:
            self.error = "бот не бачить сервер (guild_id неправильний або бота не запросили)"
            log.warning("Discord: %s; guilds: %s", self.error, [(g.id, g.name) for g in self.client.guilds])
            return
        self.error = None
        # people already sitting in voice when we connect: their leaving still counts as "everyone left"
        self.events.session_announced = self._humans_in_voice(guild) > 0
        log.info("Discord connected to %s (%d members)", guild.name, guild.member_count or 0)

    async def on_voice_state_update(self, member, before, after) -> None:
        guild = self.guild()
        if guild is None or member.guild.id != guild.id or member.bot:
            return
        was, now = self._in_voice(before, guild), self._in_voice(after, guild)
        if now and not was:
            others = [m.display_name for m in after.channel.members if m.id != member.id and not m.bot]
            muted, deafened = after.self_mute or after.mute, after.self_deaf or after.deaf
            text = self.events.joined(member.id, member.display_name, after.channel.name, others, muted, deafened)
            await self._notify(text)
        elif was and not now:
            await self._notify(self.events.left(self._humans_in_voice(guild)))
        if now and after.self_stream and not (was and before.self_stream):
            activity = self._activity(member)
            activity = activity.split(" ", 1)[1] if activity else None
            await self._notify(self.events.stream(member.id, member.display_name, after.channel.name, activity))

    # ------------------------------------------------------------------ lifecycle

    def start(self) -> None:
        self._task = asyncio.create_task(self._run(), name="discord")

    async def _run(self) -> None:
        import ssl

        import aiohttp
        import certifi

        # certifi CA bundle, same as bot.services.http (macOS python.org builds have no system certs)
        ssl_ctx = ssl.create_default_context(cafile=certifi.where())
        for delay in chain(RETRY_DELAYS, repeat(RETRY_DELAYS[-1])):
            self.client.http.connector = aiohttp.TCPConnector(limit=0, ssl=ssl_ctx)
            try:
                await self.client.start(self.token)  # once logged in, reconnects by itself on network errors
                return
            except self._discord.LoginFailure:
                self.error = "неправильний DISCORD_TOKEN"
                log.error("Discord: invalid token")
                return
            except self._discord.PrivilegedIntentsRequired:
                self.error = "у Developer Portal не увімкнено Presence Intent / Server Members Intent"
                log.error("Discord: privileged intents are not enabled")
                return
            except Exception as err:  # noqa: BLE001 - e.g. Discord itself is down during the login
                self.error = "Discord тимчасово недоступний, пробую ще"
                log.warning("Discord client stopped, next try in %s s: %r", delay, err)
            await self.client.close()  # the session can't be reused
            await asyncio.sleep(delay)
            self.client.clear()

    async def close(self) -> None:
        if not self.client.is_closed():
            await self.client.close()
        if self._task:
            self._task.cancel()
