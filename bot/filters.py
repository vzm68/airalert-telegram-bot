from __future__ import annotations

from aiogram.filters import Filter
from aiogram.types import CallbackQuery, Message

from bot.context import AppContext


class AllowedChat(Filter):
    """Configured group chats, plus private chats with admins."""

    async def __call__(self, message: Message, app: AppContext) -> bool:
        if message.chat.id in app.settings.chats:
            return True
        return message.chat.type == "private" and bool(
            message.from_user and message.from_user.id in app.settings.admins
        )


class IsAdmin(Filter):
    async def __call__(self, message: Message, app: AppContext) -> bool:
        return bool(message.from_user and message.from_user.id in app.settings.admins)


class AllowedCallback(Filter):
    """Button presses on bot messages in configured group chats."""

    async def __call__(self, callback: CallbackQuery, app: AppContext) -> bool:
        return callback.message is not None and callback.message.chat.id in app.settings.chats
