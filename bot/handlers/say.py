"""/say in reply to a voice message: the bot joins a Discord voice channel and plays it there."""

from __future__ import annotations

import asyncio
import logging
import time

from aiogram import Router
from aiogram.exceptions import TelegramAPIError
from aiogram.filters import Command
from aiogram.types import Message, ReactionTypeEmoji

from bot.context import AppContext
from bot.handlers.community import group_only
from bot.handlers.games import delete_quietly, run_background
from bot.services import bank, community
from bot.services.community import EconomyError, money
from bot.services.games import take_bet
from bot.services.titles import ensure_active
from bot.services.voice import VoiceError, to_frames

log = logging.getLogger(__name__)
router = Router(name="say")

WAITING, DONE = "👀", "👌"
_playing = asyncio.Lock()  # one at a time, the others wait in the order they came
_queue: set[tuple[int, int]] = set()  # (chat, voice message) waiting or playing
_last: dict[int, float] = {}  # user -> when they asked


async def _react(voice: Message, emoji: str | None) -> None:
    try:
        await voice.react([ReactionTypeEmoji(emoji=emoji)] if emoji else [])
    except TelegramAPIError as err:
        log.warning("Can't react to a voice message: %s", err)


def _check(message: Message, app: AppContext) -> Message:
    """The voice message to play, or an error for the user."""
    cfg, voice = app.config.say, message.reply_to_message
    if app.discord is None or not cfg.enabled:
        raise VoiceError("Discord не підключено")
    if voice is None or voice.voice is None:
        raise VoiceError("Напиши <code>/say</code> або «озвуч» у відповідь на голосове повідомлення")
    if voice.voice.duration > cfg.max_seconds:
        raise VoiceError(f"Задовге голосове, можна до {cfg.max_seconds} с")
    if (voice.chat.id, voice.message_id) in _queue:
        raise VoiceError("Це голосове вже в черзі")
    if len(_queue) >= cfg.queue:
        raise VoiceError("Черга повна, спробуй трохи згодом")
    wait = _last.get(message.from_user.id, -cfg.cooldown_seconds) + cfg.cooldown_seconds - time.monotonic()
    if wait > 0:
        raise VoiceError(f"Зачекай ще {int(wait) + 1} с")
    app.discord.voice_target()
    return voice


@router.message(Command("say"), group_only)
async def say_cmd(message: Message, app: AppContext) -> None:
    cfg, eco, user = app.config.say, app.config.economy, message.from_user
    try:
        voice = _check(message, app)
    except VoiceError as err:
        await message.reply(f"❌ {err}")
        return
    key, before = (voice.chat.id, voice.message_id), _last.get(user.id)
    _queue.add(key)  # taken before the first await: a double tap must not pay twice
    _last[user.id] = time.monotonic()
    try:
        async with app.sessionmaker() as session:
            await community.touch_user(session, user)
            await ensure_active(session, message.chat.id, user.id, app.config.reputation)
            if cfg.price:
                await take_bet(session, message.chat.id, user.id, cfg.price, "say", eco)
                await bank.deposit(session, message.chat.id, cfg.price)
            await session.commit()
    except BaseException as err:
        _queue.discard(key)
        _last[user.id] = before if before is not None else -float("inf")
        if not isinstance(err, EconomyError):
            raise
        await message.reply(f"❌ {err}")
        return
    run_background(_play(app, voice, user.id, key))
    await delete_quietly(message)


async def _play(app: AppContext, voice: Message, user_id: int, key: tuple[int, int]) -> None:
    cfg, problem = app.config.say, None
    try:
        await _react(voice, WAITING)
        async with _playing:
            data = await app.bot.download(voice.voice)
            await app.discord.play(await to_frames(data.read(), cfg.max_seconds))
    except VoiceError as err:
        log.warning("Can't play a voice message: %s (%r)", err, err.__cause__)
        problem = str(err)
    except Exception:  # noqa: BLE001 - whatever has happened, the kalets go back
        log.exception("Can't play a voice message")
        problem = "щось пішло не так"
    finally:
        _queue.discard(key)
    await _react(voice, None if problem else DONE)
    if problem:
        await _refund(app, voice, user_id, problem)


async def _refund(app: AppContext, voice: Message, user_id: int, problem: str) -> None:
    cfg, eco, chat_id = app.config.say, app.config.economy, voice.chat.id
    _last.pop(user_id, None)
    if cfg.price:
        async with app.sessionmaker() as session:
            await community.change_balance(
                session, chat_id, user_id, cfg.price, "say_refund", start_balance=eco.start_balance
            )
            await bank.settle_game(session, chat_id, cfg.price)
            await session.commit()
    back = f". {money(cfg.price, eco)} повернуто" if cfg.price else ""
    try:
        sent = await app.bot.send_message(
            chat_id, f"❌ Не вдалося озвучити: {problem}{back}", reply_to_message_id=voice.message_id
        )
        app.cleaner.later(chat_id, sent.message_id, app.config.cleanup.answers)
    except TelegramAPIError as err:
        log.warning("Can't tell about a refund in %s: %s", chat_id, err)
