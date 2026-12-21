"""Broadcasting to chats and de-duplicated error reports to admins."""

from __future__ import annotations

import html
import logging
from typing import Any

from aiogram import Bot
from aiogram.exceptions import TelegramAPIError

log = logging.getLogger(__name__)


class Notifier:
    def __init__(self, bot: Bot, chats: list[int], admins: list[int]) -> None:
        self.bot = bot
        self.chats = chats
        self.admins = admins
        # component -> error text currently reported; cleared on recovery
        self._failing: dict[str, str] = {}

    async def _send(self, chat_ids: list[int], text: str, **kwargs: Any) -> None:
        for chat_id in chat_ids:
            try:
                await self.bot.send_message(chat_id, text, **kwargs)
            except TelegramAPIError as err:
                log.warning("Failed to send to %s: %s", chat_id, err)

    async def broadcast(self, text: str, **kwargs: Any) -> None:
        await self._send(self.chats, text, **kwargs)

    async def send_to(self, chat_id: int, text: str, **kwargs: Any) -> None:
        await self._send([chat_id], text, **kwargs)

    async def admins_message(self, text: str, **kwargs: Any) -> None:
        await self._send(self.admins, text, **kwargs)

    async def failure(self, component: str, error: BaseException | str) -> None:
        """Report a failure once; repeated identical failures are only logged."""
        text = str(error) or type(error).__name__
        log.warning("%s failed: %s", component, text)
        if component in self._failing:
            return
        self._failing[component] = text
        await self.admins_message(f"⚠️ <b>{html.escape(component)}</b> не працює:\n<code>{html.escape(text)}</code>")

    async def recovered(self, component: str) -> None:
        if self._failing.pop(component, None) is not None:
            log.info("%s recovered", component)
            await self.admins_message(f"✅ <b>{html.escape(component)}</b> знову працює")
