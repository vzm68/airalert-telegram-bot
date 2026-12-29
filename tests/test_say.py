import asyncio
import io
from types import SimpleNamespace as NS

import discord
import pytest
from aiogram.methods import DeleteMessage, SetMessageReaction
from aiogram.types import Message, Voice

from bot.config import DiscordConfig
from bot.handlers import say as say_handlers
from bot.services import bank, discord_watch, voice
from bot.services.discord_watch import DiscordBridge
from bot.services.voice import VoiceError
from tests.test_discord import member, state
from tests.test_dispatch import ANNA, BOHDAN, CHAT, balance_of, env, env_app  # noqa: F401  (fixture)


class FakeVoiceClient:
    """Reads the source in a thread like discord.py does."""

    def __init__(self, error=None):
        self.error, self.heard, self.gone = error, [], False
        self._connection = NS(dave_protocol_version=1, can_encrypt=False, dave_pending_transitions={5: 1})
        if error != "keys":  # they come a bit later than the connection
            loop = asyncio.get_running_loop()
            loop.call_later(0.05, setattr, self._connection, "can_encrypt", True)
            loop.call_later(0.15, self._connection.dave_pending_transitions.clear)

    def play(self, source, *, after):
        assert isinstance(source, discord.AudioSource) and source.is_opus()
        assert self._connection.can_encrypt and not self._connection.dave_pending_transitions

        def run():
            while frame := source.read():
                self.heard.append(frame)
            after(self.error)

        self.thread = asyncio.get_running_loop().run_in_executor(None, run)

    async def disconnect(self, force=False):
        self.gone = True


def make_guild():
    guild = NS(id=5, name="Хата", stage_channels=[], me="me", voice_client=None)

    def channel(cid, name, allowed=True):
        ch = NS(id=cid, name=name, members=[], position=cid, guild=guild, clients=[], error=None)
        ch.permissions_for = lambda _me: NS(connect=allowed, speak=allowed)

        async def connect(**_kwargs):
            if ch.error == "connect":
                raise TimeoutError
            ch.clients.append(FakeVoiceClient(ch.error))
            return ch.clients[-1]

        ch.connect = connect
        return ch

    guild.voice_channels = [channel(1, "Тихий"), channel(2, "Дота"), channel(3, "Закритий", allowed=False)]
    guild.afk_channel = channel(4, "AFK")
    guild.voice_channels.append(guild.afk_channel)
    return guild


@pytest.fixture
async def studio(env, monkeypatch):  # noqa: F811
    bot, say, _ = env
    app = env_app(bot)
    say_handlers._last.clear()
    say_handlers._queue.clear()
    monkeypatch.setattr(say_handlers, "_playing", asyncio.Lock())
    monkeypatch.setattr(discord_watch, "SETTLE", 0)
    monkeypatch.setattr(discord_watch, "KEYS_TIMEOUT", 0.3)
    guild = make_guild()
    app.discord = DiscordBridge("token", DiscordConfig(), None)
    app.discord.guild = lambda: guild

    async def download(self, file):
        return io.BytesIO(file.file_id.encode())

    async def to_frames(data, max_seconds):
        if data == b"broken":
            raise VoiceError("не вдалося обробити голосове")
        return [data] * 3

    monkeypatch.setattr(type(bot), "download", download, raising=False)
    monkeypatch.setattr(say_handlers, "to_frames", to_frames)
    numbers = iter(range(900, 1000))

    def voice_message(file_id="hello", duration=5):
        n = next(numbers)
        from datetime import UTC, datetime

        return Message(
            message_id=n, date=datetime.now(UTC), chat=CHAT, from_user=BOHDAN,
            voice=Voice(file_id=file_id, file_unique_id=str(n), duration=duration),
        ).as_(bot)  # fmt: skip

    async def finish():
        from bot.handlers.games import _background

        while _background:
            await asyncio.gather(*_background)

    return bot, say, guild, voice_message, finish


def people(guild, channel, count, deaf=False):
    for i in range(count):
        m = member(channel.id * 10 + i, "М", guild)
        m.voice = state(channel)
        m.voice.self_deaf = deaf
        channel.members.append(m)


async def test_voice_is_played_where_most_people_are(studio, sessionmaker):
    bot, say, guild, voice_message, finish = studio
    quiet, dota, closed, afk = guild.voice_channels
    people(guild, quiet, 1)
    people(guild, quiet, 3, deaf=True)
    people(guild, dota, 2)
    people(guild, closed, 5)
    people(guild, afk, 6)
    msg = voice_message()
    asked = await say(ANNA, "озвуч", reply_to=msg)
    await finish()
    assert not quiet.clients and dota.clients[0].heard == [b"hello"] * 3 and dota.clients[0].gone
    reactions = [(c.message_id, c.reaction[0].emoji) for c in bot.calls if isinstance(c, SetMessageReaction)]
    assert reactions == [(msg.message_id, "👀"), (msg.message_id, "👌")]
    assert [c.message_id for c in bot.calls if isinstance(c, DeleteMessage)] == [asked.message_id]
    assert await balance_of(sessionmaker, ANNA) == 7
    async with sessionmaker() as s:
        assert await bank.balance(s, CHAT.id) == 3

    await say(ANNA, "/say", reply_to=voice_message())
    assert "Зачекай ще" in bot.texts()[-1]
    say_handlers._last.clear()
    await say(ANNA, "/say", reply_to=voice_message("second"))
    await say(BOHDAN, "/say", reply_to=voice_message("third"))
    await finish()
    assert [c.heard[0] for c in dota.clients] == [b"hello", b"second", b"third"]


async def test_nothing_is_paid_for_refusals(studio, sessionmaker, app_config):
    bot, say, guild, voice_message, finish = studio
    await say(ANNA, "/say", reply_to=voice_message())
    assert "нікому слухати" in bot.texts()[-1]
    people(guild, guild.voice_channels[2], 1)
    await say(ANNA, "/say", reply_to=voice_message())
    assert "немає прав" in bot.texts()[-1]
    people(guild, guild.voice_channels[1], 1)
    await say(ANNA, "/say")
    assert "у відповідь на голосове" in bot.texts()[-1]
    await say(ANNA, "/say", reply_to=voice_message(duration=61))
    assert "до 60 с" in bot.texts()[-1]
    app_config.say.price = 11
    msg = voice_message()
    await say(ANNA, "/say", reply_to=msg)
    assert "Недостатньо коштів" in bot.texts()[-1]
    app_config.say.price = 3
    assert await balance_of(sessionmaker, ANNA) == 10
    async with say_handlers._playing:  # something else is being played
        await say(ANNA, "/say", reply_to=msg)  # a refusal starts no cooldown and leaves nothing in the queue
        await say(BOHDAN, "/say", reply_to=msg)
        assert any("вже в черзі" in t for t in bot.texts())
    await finish()
    assert await balance_of(sessionmaker, ANNA) == 7


async def test_failures_give_the_money_back(studio, sessionmaker):
    bot, say, guild, voice_message, finish = studio
    dota = guild.voice_channels[1]
    people(guild, dota, 1)
    for error, file in (
        ("connect", "a"),
        ("keys", "a"),
        (discord.ClientException("x"), "a"),
        (RuntimeError("x"), "a"),
        (None, "broken"),
    ):
        dota.error = error
        await say(ANNA, "/say", reply_to=voice_message(file))
        await finish()
        assert "❌ Не вдалося озвучити" in bot.texts()[-1] and "3 калети 💩 повернуто" in bot.texts()[-1]
        assert await balance_of(sessionmaker, ANNA) == 10
        assert not say_handlers._queue and all(c.gone for c in dota.clients)
    async with sessionmaker() as s:
        assert await bank.balance(s, CHAT.id) == 0


async def test_no_ffmpeg(monkeypatch):
    async def missing(*_args, **_kwargs):
        raise FileNotFoundError

    monkeypatch.setattr(voice.asyncio, "create_subprocess_exec", missing)
    with pytest.raises(VoiceError, match="ffmpeg"):
        await voice.to_frames(b"x", 60)


def test_voice_encryption_fits_discord_py():
    """davey 0.2 needs prepare_transition(); a discord.py that doesn't call it plays nothing but silence."""
    import inspect

    import davey
    from discord import gateway, voice_state

    calls = inspect.getsource(gateway) + inspect.getsource(voice_state)
    assert not hasattr(davey.DaveSession, "prepare_transition") or "prepare_transition(" in calls
