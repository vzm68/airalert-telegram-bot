import asyncio
from types import SimpleNamespace as NS

import discord

from bot.config import DiscordConfig
from bot.services.discord_watch import DiscordBridge, OnlineMember, Snapshot, VoiceEvents, VoiceMember, VoiceRoom
from tests.test_dispatch import (
    ANNA,
    CHAT,
    env,  # noqa: F401  (fixture)
    env_app,
)


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


def test_snapshot_format():
    snap = Snapshot(
        guild="Хата",
        voice=[VoiceRoom("Загальний", [VoiceMember("Вася", streaming=True), VoiceMember("Петя", muted=True)])],
        online=[
            OnlineMember("Оля", activity="🎮 Dota 2"),
            OnlineMember("Діма", status="idle"),
            OnlineMember("<b>", status="dnd"),
        ],
    )
    text = snap.format()
    assert "онлайн: 5" in text
    assert "🔊 <b>Загальний</b>: Вася 📺, Петя 🔇" in text
    assert "\n\n<b>🟢 Онлайн</b>: Оля (🎮 Dota 2)\n\n" in text
    assert "<b>🌙 Відійшли</b>: Діма" in text
    assert "<b>⛔️ Не турбувати</b>: &lt;b&gt;" in text
    assert "Нікого" in Snapshot(guild="Хата").format()


def test_voice_events_cooldown_and_empty():
    clock = Clock()
    ev = VoiceEvents(DiscordConfig(cooldown_minutes=5), clock)
    assert ev.left(0) is None  # nothing announced yet
    assert ev.joined(7, "Оля", "A", [], muted=True) == "🔊 <b>Оля</b> заходить у «A» 🔇 без мікрофона"
    assert ev.joined(8, "Ліна", "A", [], muted=True, deafened=True).endswith("«A» 🎧 без звуку")
    assert ev.joined(1, "Вася", "Загальний", []) == "🔊 <b>Вася</b> заходить у «Загальний»"
    assert ev.joined(2, "Петя", "Загальний", ["Вася", "<Оля>"]).endswith(
        "у «Загальний»\n\nТам уже:\n• Вася\n• &lt;Оля&gt;"
    )
    assert ev.left(1) is None  # someone is still there
    assert ev.left(0) == "🔇 У голосових Discord нікого не лишилось 🥺"
    clock.t += 60
    assert ev.joined(1, "Вася", "Загальний", []) is None  # cooldown
    assert ev.left(0) is None  # the rejoin was not announced, so neither is leaving
    clock.t += 5 * 60
    assert ev.joined(1, "Вася", "Загальний", []) is not None
    assert ev.stream(1, "Вася", "Загальний", "Dota 2") == "📺 <b>Вася</b> стрімить у «Загальний»: Dota 2"
    assert ev.stream(1, "Вася", "Загальний", None) is None


def test_voice_events_disabled():
    ev = VoiceEvents(DiscordConfig(notify_join=False, notify_empty=False, notify_stream=False))
    assert ev.joined(1, "Вася", "A", []) is None
    ev.session_announced = True
    assert ev.left(0) is None
    assert ev.stream(1, "Вася", "A", None) is None


def make_bridge():
    sent = []

    async def send(text, old_id=None):
        sent.append(text)
        return len(sent)

    bridge = DiscordBridge("token", DiscordConfig(guild_id=5, cooldown_minutes=5), send)
    afk = NS(id=90, name="AFK", members=[], position=9)
    room = NS(id=10, name="Загальний", members=[], position=0)
    guild = NS(id=5, name="Хата", voice_channels=[room, afk], stage_channels=[], afk_channel=afk, members=[])
    bridge.guild = lambda: guild
    return bridge, guild, room, afk, sent


def member(mid, name, guild, bot=False, activities=()):
    return NS(id=mid, display_name=name, bot=bot, guild=guild, activities=list(activities), voice=None, status="online")


def state(channel=None, stream=False):
    return NS(channel=channel, self_stream=stream, self_mute=False, mute=False, self_deaf=False, deaf=False)


async def test_bridge_voice_flow():
    bridge, guild, room, afk, sent = make_bridge()
    vasya = member(1, "Вася", guild, activities=[NS(type=discord.ActivityType.playing, name="Dota 2")])
    music = member(9, "Музика", guild, bot=True)

    room.members = [music]
    await bridge.on_voice_state_update(music, state(), state(room))
    assert sent == []  # bots are not announced

    room.members = [music, vasya]
    await bridge.on_voice_state_update(vasya, state(), state(room))
    assert sent[-1] == "🔊 <b>Вася</b> заходить у «Загальний»"  # bots are not listed among those already there

    await bridge.on_voice_state_update(vasya, state(room), state(room, stream=True))
    assert sent[-1] == "📺 <b>Вася</b> стрімить у «Загальний»: Dota 2"

    room.members, afk.members = [music], [vasya]
    await bridge.on_voice_state_update(vasya, state(room, stream=True), state(afk))
    assert sent[-1] == "🔇 У голосових Discord нікого не лишилось 🥺"  # AFK and bots don't count
    assert len(sent) == 3


async def test_joins_in_a_row_are_one_message(env):  # noqa: F811
    from aiogram.methods import DeleteMessage, SendMessage

    bot, say, _ = env
    bridge, guild, room, _afk, _ = make_bridge()
    other = NS(id=11, name="Дота", members=[], position=1)
    guild.voice_channels.append(other)
    people = iter(range(1, 100))

    async def send(text, old_id=None):
        return await env_app(bot).latest.send_instead(bot, CHAT.id, text, old_id)

    bridge.send = send

    async def join(channel=room):
        """Whether the previous message was replaced."""
        i, count = next(people), len(bot.calls)
        m = member(i, f"М{i}", guild)
        channel.members.append(m)
        previous = bot.next_id
        await bridge.on_voice_state_update(m, state(), state(channel))
        sent, *deleted = bot.calls[count:]
        assert isinstance(sent, SendMessage)
        assert all(isinstance(c, DeleteMessage) and c.message_id == previous for c in deleted)
        return bool(deleted)

    assert not await join()
    assert await join()
    assert await join()
    texts = [c.text for c in bot.calls if isinstance(c, SendMessage)]
    assert texts[-1] == "🔊 <b>М3</b> заходить у «Загальний»\n\nТам уже:\n• М1\n• М2"

    await say(ANNA, "привіт")  # somebody has written after it
    assert not await join()
    assert await join()
    assert not await join(other)  # another channel

    for channel in (room, other):
        for m in list(channel.members):
            channel.members.remove(m)
            await bridge.on_voice_state_update(m, state(channel), state())
    assert "нікого не лишилось" in bot.calls[-1].text
    assert not await join()

    joined = [member(i, f"М{i}", guild) for i in (50, 51, 52)]  # at once
    count, previous = len(bot.calls), bot.next_id
    room.members += joined
    await asyncio.gather(*(bridge.on_voice_state_update(m, state(), state(room)) for m in joined))
    deleted = [c.message_id for c in bot.calls[count:] if isinstance(c, DeleteMessage)]
    assert deleted == [previous, previous + 1, previous + 2] and bot.next_id == previous + 3

    bridge.cfg.merge_joins = False
    assert not await join()


async def test_a_join_is_announced_even_if_the_old_message_is_gone(env, monkeypatch):  # noqa: F811
    from aiogram.exceptions import TelegramBadRequest

    bot, _say, _ = env
    latest = env_app(bot).latest
    first = await latest.send_instead(bot, CHAT.id, "а")

    async def gone(*_args, **_kwargs):
        raise TelegramBadRequest(method=None, message="message to delete not found")

    monkeypatch.setattr(type(bot), "delete_message", gone)
    assert await latest.send_instead(bot, CHAT.id, "б", first) == first + 1


async def test_bridge_snapshot():
    bridge, guild, room, _afk, _sent = make_bridge()
    vasya = member(1, "Вася", guild)
    vasya.voice = state(room)
    olya = member(2, "Оля", guild, activities=[NS(type=discord.ActivityType.listening, name="Spotify")])
    off = member(3, "Офлайн", guild)
    off.status = "offline"
    bot = member(4, "Музика", guild, bot=True)
    bot.voice = state(room)
    bot2 = member(5, "Jockie", guild, bot=True)
    room.members = [vasya, bot]
    guild.members = [vasya, olya, off, bot, bot2]
    text = bridge.snapshot().format()
    assert "🔊 <b>Загальний</b>: Вася" in text
    assert "<b>🟢 Онлайн</b>: Оля (🎵 Spotify)" in text
    assert "Офлайн" not in text and "онлайн: 2" in text
    assert "Музика" not in text and "Jockie" not in text


async def test_discord_command(env):  # noqa: F811
    bot, say, _ = env
    await say(ANNA, "/discord")
    assert "не підключено" in bot.texts()[-1]

    bridge, *_ = make_bridge()
    env_app(bot).discord = bridge
    await say(ANNA, "/discord")
    assert "Discord · Хата" in bot.texts()[-1]

    bridge.guild = lambda: None
    bridge.error = "неправильний DISCORD_TOKEN"
    await say(ANNA, "/ds")
    assert "неправильний DISCORD_TOKEN" in bot.texts()[-1]


async def test_login_is_retried(monkeypatch):
    """Discord may answer 503 just when the bot starts: the real client must survive a second start."""
    import discord

    from bot.services import discord_watch

    async def send(text):
        pass

    monkeypatch.setattr(discord_watch, "RETRY_DELAYS", (0,))
    bridge = discord_watch.DiscordBridge("token", DiscordConfig(), send)
    tries = []

    async def static_login(token):
        tries.append(bridge.client.is_closed())
        if len(tries) < 3:
            raise discord.DiscordException("503")
        raise discord.LoginFailure("a wrong token is final")

    monkeypatch.setattr(bridge.client.http, "static_login", static_login)
    await bridge._run()
    assert tries == [False, False, False] and "DISCORD_TOKEN" in bridge.error
    await bridge.close()
