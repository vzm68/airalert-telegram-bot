"""The daily bonus: the first counted message of a member on a new day brings it by itself."""

from __future__ import annotations

import logging
from datetime import date

from aiogram.exceptions import TelegramAPIError
from aiogram.types import Message, ReactionTypeEmoji

from bot.context import AppContext
from bot.services import daily_bonus
from bot.services.titles import is_restricted, reputation_of

log = logging.getLogger(__name__)
REACTION = "🎉"  # instead of a message for everyone every day


async def give_bonus(app: AppContext, message: Message, day: date) -> None:
    cfg, eco, chat_id, user = app.config.daily_bonus, app.config.economy, message.chat.id, message.from_user
    if not cfg.max:
        return
    async with app.sessionmaker() as session:
        if is_restricted(await reputation_of(session, chat_id, user.id)):
            return
        try:
            await daily_bonus.claim(session, chat_id, user.id, day, cfg, eco)
        except daily_bonus.AlreadyClaimed:
            return
        await session.commit()
    try:
        await message.react([ReactionTypeEmoji(emoji=REACTION)])
    except TelegramAPIError as err:  # the kalets are already there
        log.warning("Can't show the daily bonus in %s: %s", chat_id, err)
