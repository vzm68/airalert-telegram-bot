"""A box with kalets appears a few times a day at random moments; whoever taps first gets them."""

from __future__ import annotations

import asyncio
import logging
import secrets
from datetime import datetime, timedelta

from aiogram import F, Router
from aiogram.exceptions import TelegramAPIError
from aiogram.filters import Command
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

from bot.config import BoxConfig
from bot.context import AppContext
from bot.db.state import get_state, set_state
from bot.filters import AllowedCallback, IsAdmin
from bot.handlers.games import alert_text, delete_quietly
from bot.services import bank, community
from bot.services.community import EconomyError, money
from bot.services.titles import ensure_active
from bot.utils import mention, tg_name

log = logging.getLogger(__name__)
router = Router(name="box")
router.callback_query.filter(AllowedCallback())
group_only = F.chat.type.in_({"group", "supergroup"})

_lock = asyncio.Lock()  # one winner, and nobody taps before the new box is saved
_random = secrets.SystemRandom()


def _key(chat_id: int) -> str:
    """The state: {"day": today, "times": [moments still to come], "message_id": the closed box or None}."""
    return f"box:{chat_id}"


def plan_day(now: datetime, cfg: BoxConfig) -> list[datetime]:
    """Random moments of the day, one in each equal part of it. Those already past are skipped."""
    start = datetime.combine(now.date(), cfg.start, now.tzinfo)
    part = (datetime.combine(now.date(), cfg.end, now.tzinfo) - start) / max(cfg.per_day, 1)
    times = [start + part * i + timedelta(seconds=_random.uniform(0, part.total_seconds())) for i in range(cfg.per_day)]
    return [t for t in times if t > now]


async def _post(app: AppContext, chat_id: int, state: dict) -> None:
    """Send a new box; an untouched old one disappears. The caller holds the lock."""
    if old := state.get("message_id"):
        try:
            await app.bot.delete_message(chat_id, old)
        except TelegramAPIError as err:  # too old: its button says that it is too late
            log.warning("Can't delete an old box: %s", err)
    cfg = app.config.box
    kb = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="🎁 Відкрити", callback_data="box")]])
    try:
        sent = await app.bot.send_message(
            chat_id,
            f"🎁 <b>Скринька!</b>\n\nВсередині від {cfg.min} до {money(cfg.max, app.config.economy)}. "
            "Хто перший натисне, той і забирає",
            reply_markup=kb,
        )
    except TelegramAPIError as err:
        log.warning("Failed to post a box in %s: %s", chat_id, err)
        state["message_id"] = None
        return
    state["message_id"] = sent.message_id


async def box_tick(app: AppContext) -> None:
    now = datetime.now(app.config.tz)
    for chat_id in app.settings.chats:
        if chat_id >= 0:
            continue
        async with _lock, app.sessionmaker() as session:
            state = dict(await get_state(session, _key(chat_id)) or {})
            if new_day := state.get("day") != now.date().isoformat():
                state |= {
                    "day": now.date().isoformat(),
                    "times": [t.isoformat() for t in plan_day(now, app.config.box)],
                }
            left = [t for t in state["times"] if datetime.fromisoformat(t) > now]
            due = len(left) < len(state["times"])  # several missed while the bot was off = one box
            state["times"] = left
            if due and not await bank.waiting(session, chat_id):  # a bank with a queue gives no presents
                await _post(app, chat_id, state)
            if due or new_day:
                await set_state(session, _key(chat_id), state)
                await session.commit()


@router.message(Command("box"), group_only, IsAdmin())
async def box_cmd(message: Message, app: AppContext) -> None:
    """Admin: an extra box right now."""
    chat_id = message.chat.id
    async with _lock, app.sessionmaker() as session:
        if await bank.waiting(session, chat_id):
            await message.reply("🆘 Банк у скрутному становищі: спершу виплати вкладникам")
            return
        state = {"day": None, "times": []} | (await get_state(session, _key(chat_id)) or {})
        await _post(app, chat_id, state)
        await set_state(session, _key(chat_id), state)
        await session.commit()
    await delete_quietly(message)


@router.callback_query(F.data == "box")
async def open_box(callback: CallbackQuery, app: AppContext) -> None:
    msg, user, eco = callback.message, callback.from_user, app.config.economy
    chat_id = msg.chat.id
    try:
        async with _lock, app.sessionmaker() as session:
            state = dict(await get_state(session, _key(chat_id)) or {})
            if state.get("message_id") != msg.message_id:
                raise EconomyError("Запізно, скриньку вже забрали")
            await community.touch_user(session, user)
            await ensure_active(session, chat_id, user.id, app.config.reputation)
            amount = _random.randint(app.config.box.min, app.config.box.max)
            await bank.settle_game(session, chat_id, amount)  # paid by the bank
            member = await community.change_balance(
                session, chat_id, user.id, amount, "box", start_balance=eco.start_balance
            )
            await set_state(session, _key(chat_id), state | {"message_id": None})
            await session.commit()
    except EconomyError as err:
        await callback.answer(alert_text(err), show_alert=True)
        return
    await callback.answer(f"🎁 +{amount}! Баланс: {member.balance}")
    text = f"🎁 {mention(user.id, tg_name(user))} відкриває скриньку: <b>+{money(amount, eco)}</b>"
    try:
        await callback.bot.edit_message_text(text, chat_id=chat_id, message_id=msg.message_id)
    except TelegramAPIError as err:
        log.warning("Failed to show who opened the box: %s", err)
