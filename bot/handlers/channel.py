"""New posts of the owner's channel are forwarded to the group.

A channel is linked by itself when an admin of the bot makes the bot an admin there, and unlinked when it is removed.
Channels where somebody else adds the bot are ignored, so nobody can post to the group this way.
"""

from __future__ import annotations

import asyncio
import html
import logging

from aiogram import F, Router
from aiogram.enums import ContentType
from aiogram.exceptions import TelegramAPIError
from aiogram.types import ChatMemberUpdated, Message

from bot.context import AppContext
from bot.db.state import get_state, set_state

log = logging.getLogger(__name__)
router = Router(name="channel")

KEY = "channels"  # ids of the linked ones
ALBUM_WAIT = 2.0  # seconds: photos of one album come as separate posts
POSTS = {
    ContentType.TEXT, ContentType.PHOTO, ContentType.VIDEO, ContentType.ANIMATION, ContentType.AUDIO,
    ContentType.DOCUMENT, ContentType.VOICE, ContentType.VIDEO_NOTE, ContentType.STICKER, ContentType.POLL,
    ContentType.STORY, ContentType.LOCATION, ContentType.VENUE, ContentType.CONTACT, ContentType.DICE,
}  # fmt: skip  # not the service ones: a pinned post, a new title...

_albums: dict[tuple[int, str], list[int]] = {}  # (channel, album) -> posts collected so far


@router.my_chat_member(F.chat.type == "channel")
async def bot_in_channel(event: ChatMemberUpdated, app: AppContext) -> None:
    chat, by = event.chat, event.from_user
    added = event.new_chat_member.status == "administrator"
    if added and by.id not in app.settings.admins:
        log.warning("Channel %s is not linked: the bot was added there by %s, not by its admin", chat.id, by.id)
        return
    async with app.sessionmaker() as session:
        channels = await get_state(session, KEY, [])
        if added == (chat.id in channels):  # e.g. only the rights were changed
            return
        await set_state(session, KEY, [*channels, chat.id] if added else [c for c in channels if c != chat.id])
        await session.commit()
    title = html.escape(chat.title or str(chat.id))
    await app.notifier.admins_message(
        f"📢 Канал «{title}» підключено: нові пости пересилатиму в групу"
        if added
        else f"📢 Канал «{title}» відключено, пости більше не пересилаю"
    )


@router.channel_post(F.content_type.in_(POSTS))
async def new_post(message: Message, app: AppContext) -> None:
    channel = message.chat.id
    async with app.sessionmaker() as session:
        if channel not in await get_state(session, KEY, []):
            return
    ids = [message.message_id]
    if message.media_group_id:
        album = (channel, message.media_group_id)
        if album in _albums:
            _albums[album].append(message.message_id)
            return
        _albums[album] = ids
        await asyncio.sleep(ALBUM_WAIT)
        ids = sorted(_albums.pop(album))
    for chat_id in app.settings.chats:
        if chat_id >= 0:  # groups only
            continue
        try:
            await app.bot.forward_messages(chat_id, channel, ids)
        except TelegramAPIError as err:  # e.g. forwarding is forbidden in the channel
            await app.notifier.failure("Пересилання з каналу", err)
        else:
            await app.notifier.recovered("Пересилання з каналу")
