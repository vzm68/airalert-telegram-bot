"""Count every human message in configured group chats (runs before any handler)."""

from __future__ import annotations

import logging
import re
from collections.abc import Awaitable, Callable
from typing import Any

from aiogram import BaseMiddleware
from aiogram.exceptions import TelegramAPIError
from aiogram.types import Message, TelegramObject

from bot.middlewares.daily import give_bonus
from bot.middlewares.words import command_for
from bot.services import community
from bot.services.spam import SpamGuard

log = logging.getLogger(__name__)

# content that counts as "a message"; service events (joins, pins, title changes...) don't
COUNTED = (
    "text", "caption", "photo", "video", "video_note", "voice",
    "audio", "document", "poll", "location", "contact", "story", "animation",
)  # fmt: skip
# easy to spam, so never counted; `dice` = 🎲 🎯 🎰 sent by a member. GIFs do count, see services/spam.py
NOT_COUNTED = ("sticker", "dice")
# keycap emoji (1️⃣ #️⃣) contain a plain digit; drop them before looking for real words
KEYCAP_RE = re.compile("[0-9#*]\ufe0f?\u20e3")


def has_words(text: str) -> bool:
    """False for messages made only of emoji, punctuation and spaces: "😂😂😂", "🔥 !!!", "1️⃣2️⃣"."""
    return any(ch.isalnum() for ch in KEYCAP_RE.sub("", text))


def is_counted(message: Message) -> bool:
    if message.text and message.text.startswith("/"):
        return False  # commands don't count
    if command_for(message):
        return False  # «баланс» is a command too
    if any(getattr(message, attr, None) for attr in NOT_COUNTED):
        return False
    if message.text is not None and not has_words(message.text):
        return False  # emoji-only text (custom emoji included) is too easy to spam
    return any(getattr(message, attr, None) for attr in COUNTED)


def is_tracked(message: Message, chats: list[int]) -> bool:
    return (
        message.chat.type in ("group", "supergroup")
        and message.chat.id in chats
        and message.from_user is not None
        and not message.from_user.is_bot
        and message.sender_chat is None  # anonymous admins / channel posts
    )


class StatsMiddleware(BaseMiddleware):
    def __init__(self) -> None:
        self._guard = SpamGuard()

    async def __call__(
        self,
        handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: dict[str, Any],
    ) -> Any:
        app = data.get("app")
        if app is not None and isinstance(event, Message) and is_tracked(event, app.settings.chats):
            cfg, warn = app.config.antispam, False
            try:
                count = is_counted(event)
                if count:
                    count, warn = self._guard.check(event, cfg)
                local = event.date.astimezone(app.config.tz)
                async with app.sessionmaker() as session:
                    await community.record_message(
                        session,
                        chat_id=event.chat.id,
                        user=event.from_user,
                        message_id=event.message_id,
                        sent_at=event.date,
                        day=local.date(),
                        count=count,
                        start_balance=app.config.economy.start_balance,
                    )
                    await session.commit()
                if count:
                    await give_bonus(app, event, local.date())
            except Exception:  # stats must never break message handling
                log.exception("Failed to record message stats")
            if warn:
                try:
                    await event.reply(
                        "🛑 Досить спамити гіфками й короткими повідомленнями! "
                        f"Наступні {cfg.ignore_minutes} хв твої повідомлення не рахуються"
                    )
                except TelegramAPIError as err:
                    log.warning("Can't warn about spam in %s: %s", event.chat.id, err)
        return await handler(event, data)
