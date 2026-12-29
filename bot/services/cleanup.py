"""Keeps the chat clean: panels nobody uses, answers to commands and errors are deleted after a while.

What to delete is noticed in three places: every request the bot makes (a message with a «close» button is a panel),
every incoming message (the answer to a command, together with the command) and every tap (the panel is in use).
The changes are collected in memory and saved by the job: a request is often made inside an open transaction,
where a second one would wait for the lock forever. The table lets the messages be deleted after a restart too.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from aiogram import Bot
from aiogram.exceptions import TelegramAPIError
from aiogram.methods import DeleteMessage, EditMessageReplyMarkup, EditMessageText, SendMessage
from aiogram.types import CallbackQuery, InlineKeyboardMarkup, Message
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import async_sessionmaker

from bot.config import CleanupConfig
from bot.db.models import CleanupMessage

log = logging.getLogger(__name__)

TABLES = {"rl", "bj", "cr", "slot"}  # callback prefixes of games
# commands that only show something; the answers to all others (transfers, loans, titles...) stay
SHOWING = {
    "stats", "me", "top", "chatstats", "balance", "bal", "rich", "rep", "titles", "help", "shop", "purchases",
    "weather", "currency", "rates", "usd", "crypto", "price", "discord", "ds",
    "alerts", "alert", "power", "light", "outages", "graph", "sensors",
    "reminders", "deposit", "withdraw",
}  # fmt: skip
ERRORS = ("❌", "⏳", "🚫")
BATCH = 100  # Telegram deletes at most this many messages at once

_sent: ContextVar[list[tuple[int, SendMessage]] | None] = ContextVar("sent", default=None)


@dataclass(slots=True)
class Planned:
    delete_at: datetime
    seconds: int
    panel: bool
    command_id: int | None = None


Key = tuple[int, int]  # (chat, message)
KEEP, TOUCH, RELEASE = "keep", "touch", "release"  # forget it; the panel is in use; forget it unless it is a panel


def _panel_prefix(markup: Any) -> str | None:
    """The callback prefix of a keyboard with a «close» button."""
    if isinstance(markup, InlineKeyboardMarkup):
        for row in markup.inline_keyboard:
            for button in row:
                parts = (button.callback_data or "").split(":")
                if "close" in parts[1:]:
                    return parts[0]
    return None


def command_of(message: Message) -> tuple[str, bool]:
    """("top", has arguments); an empty name for a usual message."""
    words = (message.text or "").split()
    if not words or not words[0].startswith("/"):
        return "", False
    return words[0][1:].split("@")[0].lower(), len(words) > 1


class Cleaner:
    def __init__(self, cfg: CleanupConfig, chats: list[int]) -> None:
        self.cfg = cfg
        self.chats = chats
        self._changes: dict[Key, Planned | str] = {}

    # -------------------------------------------------------------- planning

    def _active(self, chat_id: Any) -> bool:
        return self.cfg.enabled and isinstance(chat_id, int) and chat_id < 0 and chat_id in self.chats

    def later(
        self, chat_id: int, message_id: int, seconds: int, *, panel: bool = False, command_id: int | None = None
    ) -> None:
        """Delete the message in `seconds`; 0 = never."""
        if self._active(chat_id):
            at = datetime.now(UTC) + timedelta(seconds=seconds)
            self._changes[chat_id, message_id] = Planned(at, seconds, panel, command_id) if seconds else KEEP

    def _change(self, chat_id: int, message_id: int, change: str) -> None:
        if not self._active(chat_id):
            return
        planned = self._changes.get((chat_id, message_id))
        if isinstance(planned, Planned) and change == TOUCH:
            planned.delete_at = datetime.now(UTC) + timedelta(seconds=planned.seconds)
        elif isinstance(planned, Planned) and change == RELEASE and planned.panel:
            pass
        elif planned != KEEP:
            self._changes[chat_id, message_id] = KEEP if isinstance(planned, Planned) else change

    # -------------------------------------------------------------- noticing

    async def on_request(self, make_request: Callable, bot: Bot, method: Any) -> Any:
        """Middleware of the bot's session."""
        result = await make_request(bot, method)
        if isinstance(method, SendMessage) and isinstance(result, Message):
            message_id = result.message_id
            if (sent := _sent.get()) is not None:
                sent.append((message_id, method))
        elif isinstance(method, EditMessageText | EditMessageReplyMarkup | DeleteMessage):
            message_id = method.message_id
        else:
            return result
        if message_id and self._active(method.chat_id):
            if prefix := _panel_prefix(getattr(method, "reply_markup", None)):
                seconds = self.cfg.tables if prefix in TABLES else self.cfg.panels
                self.later(method.chat_id, message_id, seconds, panel=True)
            elif not isinstance(method, SendMessage):  # a round goes on there, or it has become a result to keep
                self._change(method.chat_id, message_id, KEEP)
        return result

    async def on_message(self, handler: Callable, event: Message, data: dict[str, Any]) -> Any:
        """Middleware for messages, after the one that turns words into commands."""
        if not self._active(event.chat.id):
            return await handler(event, data)
        command, has_args = command_of(event)
        reply = event.reply_to_message
        if reply and not command and reply.from_user and reply.from_user.id == event.bot.id:
            self._change(event.chat.id, reply.message_id, RELEASE)  # a talk about it: don't take the quote away
        token = _sent.set(sent := [])
        try:
            return await handler(event, data)
        finally:
            _sent.reset(token)
            for message_id, method in sent:
                if method.chat_id == event.chat.id and not _panel_prefix(method.reply_markup):
                    self._plan_answer(event, message_id, method, command, has_args)

    def _plan_answer(self, event: Message, message_id: int, method: SendMessage, command: str, has_args: bool) -> None:
        hint = command and method.reply_markup is None and f"<code>/{command}" in method.text
        if method.text.startswith(ERRORS) or (hint and command not in SHOWING):
            seconds = self.cfg.errors
        elif command in SHOWING or (command == "day" and not has_args):
            seconds = self.cfg.answers
        else:
            return
        # only a command is deleted with its answer, never a usual message of a member
        self.later(event.chat.id, message_id, seconds, command_id=event.message_id if command else None)

    async def on_callback(self, handler: Callable, event: CallbackQuery, data: dict[str, Any]) -> Any:
        """Middleware for buttons: a panel in use stays."""
        if event.message:
            self._change(event.message.chat.id, event.message.message_id, TOUCH)
        return await handler(event, data)

    # -------------------------------------------------------------- deleting

    async def _save(self, sessionmaker: async_sessionmaker) -> None:
        changes, self._changes = self._changes, {}
        if not changes:
            return
        now = datetime.now(UTC)
        async with sessionmaker() as session:
            for (chat_id, message_id), change in changes.items():
                row = await session.get(CleanupMessage, (chat_id, message_id))
                if isinstance(change, Planned):
                    row = row or CleanupMessage(chat_id=chat_id, message_id=message_id)
                    row.delete_at, row.seconds, row.panel = change.delete_at, change.seconds, change.panel
                    row.command_id = change.command_id
                    session.add(row)
                elif row and change == TOUCH:
                    row.delete_at = now + timedelta(seconds=row.seconds)
                elif row and (change == KEEP or not row.panel):
                    await session.delete(row)
            await session.commit()

    async def tick(self, bot: Bot, sessionmaker: async_sessionmaker) -> None:
        if not self.cfg.enabled:
            return
        await self._save(sessionmaker)
        async with sessionmaker() as session:
            due = (
                await session.scalars(select(CleanupMessage).where(CleanupMessage.delete_at <= datetime.now(UTC)))
            ).all()
            if not due:
                return
            by_chat: dict[int, list[int]] = {}
            for row in due:
                ids = by_chat.setdefault(row.chat_id, [])
                ids += [row.message_id] + [row.command_id] * bool(row.command_id)
            # one try: a message that can't be deleted now (too old, no rights) can't be deleted later either
            await session.execute(
                delete(CleanupMessage).where(CleanupMessage.delete_at <= max(row.delete_at for row in due))
            )
            await session.commit()
        for chat_id, ids in by_chat.items():
            for i in range(0, len(ids), BATCH):
                await _delete(bot, chat_id, ids[i : i + BATCH])


async def _delete(bot: Bot, chat_id: int, ids: list[int]) -> None:
    try:
        await bot.delete_messages(chat_id, ids)  # skips those that are already gone
    except TelegramAPIError as err:
        log.warning("Can't clean up %d messages in %s: %s", len(ids), chat_id, err)
