"""Reputation from emoji reactions on members' messages."""

from __future__ import annotations

import html
import logging
import time as monotime
from datetime import UTC, datetime, time

from aiogram import Bot, Router
from aiogram.exceptions import TelegramAPIError
from aiogram.types import MessageReactionUpdated, ReactionTypeEmoji

from bot.config import ReputationConfig
from bot.context import AppContext
from bot.db.models import User
from bot.services import community
from bot.services.titles import is_restricted, reputation_of, title_for

log = logging.getLogger(__name__)
router = Router(name="reactions")


def _norm(emoji: str) -> str:
    return emoji.replace("\ufe0f", "")  # "❤️" and "❤" are the same reaction


def reaction_value(reactions: list, cfg: ReputationConfig) -> int:
    emojis = {_norm(r.emoji) for r in reactions if isinstance(r, ReactionTypeEmoji)}
    if emojis & {_norm(e) for e in cfg.positive}:
        return 1
    if emojis & {_norm(e) for e in cfg.negative}:
        return -1
    return 0


ANNOUNCE_COOLDOWN = 600  # seconds between title announcements for the same member
# (chat, user) -> (when, announced title, reputation at that moment)
_last_announce: dict[tuple[int, int], tuple[float, str, int]] = {}
_last_restriction: dict[tuple[int, int], float] = {}  # when crossing the "restricted" border was last told
_missed: set[tuple[int, int]] = set()  # changes held back by the cooldown, see announce_missed_titles


@router.message_reaction()
async def on_reaction(event: MessageReactionUpdated, app: AppContext, bot: Bot) -> None:
    if event.chat.id not in app.settings.chats or event.user is None or event.user.is_bot:
        return
    value = reaction_value(event.new_reaction, app.config.reputation)
    # DB stores UTC; local midnight converted to UTC
    day_start = datetime.combine(datetime.now(app.config.tz).date(), time(0), app.config.tz).astimezone(UTC)
    async with app.sessionmaker() as session:
        if value != 0 and is_restricted(await reputation_of(session, event.chat.id, event.user.id)):
            return  # restricted members can't vote (removing an earlier vote is still allowed)
        result = await community.apply_vote(
            session,
            chat_id=event.chat.id,
            message_id=event.message_id,
            voter_id=event.user.id,
            value=value,
            day_start=day_start,
            daily_limit=app.config.reputation.daily_limit,
            start_balance=app.config.economy.start_balance,
            burst_votes=app.config.reputation.burst_votes,
            burst_minutes=app.config.reputation.burst_minutes,
        )
        await session.commit()
    if not result:
        return
    log.info("Reputation %+d for %s from %s", result.delta, result.author_id, event.user.id)
    await announce_title_change(app, bot, event.chat.id, result.author_id, result.reputation - result.delta,
                                result.reputation)  # fmt: skip


async def announce_title_change(app: AppContext, bot: Bot, chat_id: int, user_id: int, old: int, new: int) -> None:
    cfg = app.config.reputation
    old_title, new_title = title_for(old, cfg), title_for(new, cfg)
    if old_title == new_title:
        return
    key = (chat_id, user_id)
    now = monotime.monotonic()
    # Toggling a reaction on a border must not spam, so changes within the cooldown wait for its end.
    # Becoming (or ceasing to be) restricted changes what a member may do: it waits only for its own kind.
    if is_restricted(new) != is_restricted(old):
        last_at = _last_restriction.get(key, float("-inf"))
    else:
        last_at = _last_announce[key][0] if key in _last_announce else float("-inf")
    if now - last_at < ANNOUNCE_COOLDOWN:
        _missed.add(key)
        return
    await _announce(app, bot, chat_id, user_id, old, new)


async def announce_missed_titles(app: AppContext) -> None:
    """Once the cooldown is over, tell the final title if it differs from the last announced one."""
    now = monotime.monotonic()
    for key in list(_missed):
        last_at, last_title, last_reputation = _last_announce[key]
        if now - last_at < ANNOUNCE_COOLDOWN:
            continue
        _missed.discard(key)
        async with app.sessionmaker() as session:
            reputation = await reputation_of(session, *key)
        if title_for(reputation, app.config.reputation) != last_title:
            await _announce(app, app.bot, *key, last_reputation, reputation)


def title_shown(app: AppContext, chat_id: int, user_id: int, reputation: int) -> None:
    """The nightly summary has already told the chat about this title."""
    if last := _last_announce.get((chat_id, user_id)):
        title = title_for(reputation, app.config.reputation)
        _last_announce[chat_id, user_id] = (last[0], title, reputation)


async def _announce(app: AppContext, bot: Bot, chat_id: int, user_id: int, old: int, new: int) -> None:
    cfg = app.config.reputation
    new_title = title_for(new, cfg)
    _last_announce[chat_id, user_id] = (monotime.monotonic(), new_title, new)
    _missed.discard((chat_id, user_id))
    if is_restricted(new) != is_restricted(old):
        _last_restriction[chat_id, user_id] = monotime.monotonic()
    async with app.sessionmaker() as session:
        user = await session.get(User, user_id)
    name = html.escape(user.display_name if user else str(user_id))
    title = html.escape(new_title)
    if is_restricted(new):
        text = (f"🚫 <b>{name}</b> тепер «{title}» ({new:+d}). Ігри, магазин, перекази та розіграші закриті, "
                "доки репутація не підніметься до 0")  # fmt: skip
    elif is_restricted(old):
        text = f"✅ <b>{name}</b> більше не «{html.escape(cfg.restricted_title)}»: тепер «{title}» і знову в грі"
    elif new > old:
        text = f"🏷 <b>{name}</b> отримує титул «{title}» ({new:+d}) 🎉"
    else:
        text = f"🏷 <b>{name}</b> понижено до «{title}» ({new:+d})"
    try:
        await bot.send_message(chat_id, text, disable_notification=True)
    except TelegramAPIError as err:
        log.warning("Failed to announce title change: %s", err)
