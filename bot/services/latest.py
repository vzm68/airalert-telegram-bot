"""Which message is the last one in a chat: while nobody has written after it, a newer one can take its place.

Kept in memory: after a restart nothing is known, so the next message is simply a new one.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Any

from aiogram import Bot
from aiogram.exceptions import TelegramAPIError
from aiogram.types import Message

log = logging.getLogger(__name__)

SENDING = ("Send", "Forward", "Copy")  # edits return a message too, but an old one


class LatestMessages:
    def __init__(self) -> None:
        self._last: dict[int, int] = {}

    async def on_request(self, make_request: Callable, bot: Bot, method: Any) -> Any:
        """Middleware of the bot's session."""
        result = await make_request(bot, method)
        if type(method).__name__.startswith(SENDING):
            for message in result if isinstance(result, list) else [result]:
                if isinstance(message, Message):
                    self._last[message.chat.id] = message.message_id
        return result

    async def on_message(self, handler: Callable, event: Message, data: dict[str, Any]) -> Any:
        """Middleware for messages."""
        self._last[event.chat.id] = event.message_id
        return await handler(event, data)

    async def send_instead(self, bot: Bot, chat_id: int, text: str, old_id: int | None = None) -> int | None:
        """Send a message; `old_id` is deleted if it was still the last one. Unlike an edit, it notifies the members."""
        replace = old_id is not None and self._last.get(chat_id) == old_id
        try:
            sent = await bot.send_message(chat_id, text)
        except TelegramAPIError as err:
            log.warning("Failed to send to %s: %s", chat_id, err)
            return None
        if replace:
            try:
                await bot.delete_message(chat_id, old_id)
            except TelegramAPIError as err:  # e.g. somebody has deleted it
                log.info("Can't delete the previous message in %s: %s", chat_id, err)
        return sent.message_id
