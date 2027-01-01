import asyncio
from datetime import UTC, datetime
from itertools import count

import pytest
from aiogram.methods import ForwardMessages
from aiogram.types import (
    Chat,
    ChatMemberAdministrator,
    ChatMemberLeft,
    ChatMemberUpdated,
    Message,
    PhotoSize,
    Update,
)

from bot.handlers import channel
from tests.test_dispatch import ANNA, BOHDAN, CHAT, env  # noqa: F401  (fixture)

NEWS = Chat(id=-100500, type="channel", title="Мій <канал>")
RIGHTS = {name: False for name, f in ChatMemberAdministrator.model_fields.items() if f.annotation is bool}


@pytest.fixture
def chan(env, monkeypatch):  # noqa: F811
    bot, _, _ = env
    monkeypatch.setattr(channel, "ALBUM_WAIT", 0.05)
    channel._albums.clear()
    ids = count(1)

    async def feed(**kwargs):
        await bot._dp.feed_update(bot, Update(update_id=90_000 + next(ids), **kwargs))

    async def bot_status(by, admin, chat=NEWS):
        me = bot_user(bot)
        states = [ChatMemberLeft(user=me), ChatMemberAdministrator(user=me, **RIGHTS)]
        old, new = states if admin else states[::-1]
        await feed(
            my_chat_member=ChatMemberUpdated(
                chat=chat, from_user=by, date=datetime.now(UTC), old_chat_member=old, new_chat_member=new
            )
        )

    async def post(n, **kwargs):
        content = kwargs or {"text": "новина"}
        await feed(channel_post=Message(message_id=n, date=datetime.now(UTC), chat=NEWS, **content))

    def forwarded():
        return [(c.chat_id, c.from_chat_id, c.message_ids) for c in bot.calls if isinstance(c, ForwardMessages)]

    return bot, bot_status, post, forwarded


def bot_user(bot):
    return ANNA.model_copy(update={"id": bot.id, "is_bot": True, "username": "b"})


async def test_posts_go_to_the_group(chan):
    bot, bot_status, post, forwarded = chan
    await post(1)
    assert forwarded() == []  # not linked yet
    await bot_status(ANNA, True)
    assert "«Мій &lt;канал&gt;» підключено" in bot.texts()[-1] and bot.calls[-1].chat_id == ANNA.id
    await post(2)
    await post(3, new_chat_title="Інша назва")  # a service message
    assert forwarded() == [(CHAT.id, NEWS.id, [2])]
    await bot_status(ANNA, False)
    assert "відключено" in bot.texts()[-1]
    await post(4)
    assert len(forwarded()) == 1


async def test_an_album_is_forwarded_whole(chan):
    _, bot_status, post, forwarded = chan
    await bot_status(ANNA, True)
    photo = [PhotoSize(file_id="f", file_unique_id="u", width=1, height=1)]
    await asyncio.gather(*(post(n, photo=photo, media_group_id="g") for n in (12, 11, 13)))
    assert forwarded() == [(CHAT.id, NEWS.id, [11, 12, 13])]
    assert channel._albums == {}


async def test_a_stranger_cant_link_a_channel(chan):
    bot, bot_status, post, forwarded = chan
    await bot_status(BOHDAN, True)
    await post(1)
    assert bot.calls == []
