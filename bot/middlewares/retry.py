"""Wait and retry when Telegram answers "Too Many Requests: retry after N"."""

from __future__ import annotations

import asyncio
import logging

from aiogram import Bot
from aiogram.client.session.middlewares.base import BaseRequestMiddleware, NextRequestMiddlewareType
from aiogram.exceptions import TelegramRetryAfter
from aiogram.methods import Response, TelegramMethod
from aiogram.methods.base import TelegramType

log = logging.getLogger(__name__)


class RetryAfterMiddleware(BaseRequestMiddleware):
    def __init__(self, attempts: int = 4, max_wait: float = 60) -> None:
        self.attempts = attempts
        self.max_wait = max_wait

    async def __call__(
        self,
        make_request: NextRequestMiddlewareType[TelegramType],
        bot: Bot,
        method: TelegramMethod[TelegramType],
    ) -> Response[TelegramType]:
        for attempt in range(1, self.attempts + 1):
            try:
                return await make_request(bot, method)
            except TelegramRetryAfter as err:
                if attempt == self.attempts or err.retry_after > self.max_wait:
                    raise
                log.warning("Flood control on %s: waiting %ss (attempt %d)", type(method).__name__,
                            err.retry_after, attempt)  # fmt: skip
                await asyncio.sleep(err.retry_after + 0.5)
        raise AssertionError("unreachable")
