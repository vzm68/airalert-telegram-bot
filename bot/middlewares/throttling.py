"""Per-user cooldown for handlers marked with flags={"throttle": seconds}."""

from __future__ import annotations

import time
from collections.abc import Awaitable, Callable
from typing import Any

from aiogram import BaseMiddleware
from aiogram.dispatcher.flags import get_flag
from aiogram.types import Message, TelegramObject


class ThrottlingMiddleware(BaseMiddleware):
    def __init__(self) -> None:
        self._last: dict[tuple[int, str], float] = {}

    async def __call__(
        self,
        handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: dict[str, Any],
    ) -> Any:
        seconds = get_flag(data, "throttle")
        if not seconds or not isinstance(event, Message) or not event.from_user:
            return await handler(event, data)
        handler_obj = data.get("handler")
        name = getattr(getattr(handler_obj, "callback", None), "__name__", "handler")
        key = (event.from_user.id, name)
        now = time.monotonic()
        wait = self._last.get(key, 0) + seconds - now
        if wait > 0:
            await event.reply(f"⏳ Не так швидко — спробуй через {wait:.0f} с.")
            return None
        self._last[key] = now
        return await handler(event, data)
