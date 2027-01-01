"""Plain words instead of commands: a message that is just «баланс» works like /balance."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any

from aiogram import BaseMiddleware
from aiogram.types import Message, TelegramObject

from bot.services import wheel

COMMAND_WORDS = {
    "баланс": "balance",
    "рейтинг": "rep",
    "топ чату": "top", "топ чата": "top", "топ дня": "top день", "топ слів": "top слова",  # just «топ» is praise
    "багаті": "rich", "багатії": "rich", "богатые": "rich",
    "статистика": "stats", "стата": "stats",
    "рулетка": "roulette",
    "21": "blackjack", "блекджек": "blackjack", "блэкджек": "blackjack",
    "краш": "crash",
    "біржа": "exchange", "биржа": "exchange",
    "слот": "slot",
    "банк": "bank",
    "озвуч": "say", "озвучити": "say", "озвучь": "say",
    "хто дня": "day", "кто дня": "day",
}  # fmt: skip


def command_for(message: Message) -> str | None:
    """Only the word alone counts, so normal talk («ну і топ») is never taken for a command."""
    if message.chat.type not in ("group", "supergroup") or not message.text or message.forward_origin:
        return None
    return COMMAND_WORDS.get(" ".join(message.text.lower().rstrip("?").split()))


class WordsMiddleware(BaseMiddleware):
    """Turns the word into the command, so filters, cooldowns and replies work as usual. Runs after the stats."""

    async def __call__(
        self,
        handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: dict[str, Any],
    ) -> Any:
        if isinstance(event, Message) and (command := command_for(event)):
            async with data["app"].sessionmaker() as session:
                game = await wheel.active(session, event.chat.id)
            # the hidden word of «Поле чудес» may be «рулетка»: then it is the right guess
            if game is None or wheel.normalize(event.text) != game.word:
                event = event.model_copy(update={"text": f"/{command}", "entities": None})
        return await handler(event, data)
