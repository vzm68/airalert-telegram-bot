"""/lottery: the daily lottery lives in one shared message with buy buttons, moved down by reminders."""

from __future__ import annotations

import html
import logging
from datetime import date, datetime

from aiogram import F, Router
from aiogram.exceptions import TelegramAPIError
from aiogram.filters import Command, CommandObject
from aiogram.filters.callback_data import CallbackData
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message
from aiogram.types import User as TgUser

from bot.context import AppContext
from bot.db.models import User
from bot.db.state import get_state, set_state
from bot.filters import AllowedCallback
from bot.handlers.games import alert_text, delete_quietly, first_int
from bot.services import community, games
from bot.services.community import EconomyError, money
from bot.services.titles import ensure_active

log = logging.getLogger(__name__)
router = Router(name="lottery")
router.callback_query.filter(AllowedCallback())
group_only = F.chat.type.in_({"group", "supergroup"})

BUY = (1, 3, 5)
MAX_NAMES = 20


class LotteryCb(CallbackData, prefix="lot"):
    count: int
    day: str


def _today(app: AppContext) -> date:
    return datetime.now(app.config.tz).date()


def _panel_key(chat_id: int) -> str:
    return f"lottery_panel:{chat_id}"


async def panel_text(app: AppContext, chat_id: int, day: date, heading: str = "") -> str:
    eco, cfg = app.config.economy, app.config.games.lottery
    async with app.sessionmaker() as session:
        state = await games.lottery_state(session, chat_id, day, cfg)
        users = {uid: await session.get(User, uid) for uid, _ in state.entries}
    draw = eco.rewards_time.strftime("%H:%M")
    lines = [f"{heading or '🎟 <b>Лотерея дня</b>'} · розіграш о {draw}", ""]
    if state.entries:
        lines.append(f"Призовий фонд: <b>{money(state.pot, eco)}</b>")
        for uid, tickets in sorted(state.entries, key=lambda x: -x[1])[:MAX_NAMES]:
            name = html.escape(users[uid].display_name if users[uid] else str(uid))
            lines.append(f"👤 {name} — {tickets} квит. (шанс {tickets / state.tickets:.0%})")
        if state.players > MAX_NAMES:
            lines.append(f"…і ще {state.players - MAX_NAMES}")
        if state.players == 1:
            lines += ["", "🙋 Потрібен хоча б ще один гравець, інакше гроші просто повернуться"]
    else:
        lines.append("Квитків ще ніхто не купив. Будь першим!")
    lines += ["", f"Квиток — {money(cfg.ticket_price, eco)}. Переможець забирає {100 - int(cfg.fee * 100)}% фонду"]
    return "\n".join(lines)


def _keyboard(app: AppContext, day: date) -> InlineKeyboardMarkup:
    price = app.config.games.lottery.ticket_price
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text=f"🎟 {n} за {n * price}", callback_data=LotteryCb(count=n, day=day.isoformat()).pack()
                )
                for n in BUY
            ]
        ]
    )


async def _delete_panel(app: AppContext, chat_id: int, message_id: int) -> None:
    try:
        await app.bot.delete_message(chat_id, message_id)
    except TelegramAPIError:
        pass  # no admin rights or too old


async def post_panel(app: AppContext, chat_id: int, heading: str = "") -> None:
    """Put the panel at the bottom of the chat; there is only one at a time."""
    day = _today(app)
    text = await panel_text(app, chat_id, day, heading)
    sent = await app.bot.send_message(chat_id, text, reply_markup=_keyboard(app, day))
    async with app.sessionmaker() as session:
        old = await get_state(session, _panel_key(chat_id))
        await set_state(session, _panel_key(chat_id), {"message_id": sent.message_id, "day": day.isoformat()})
        await session.commit()
    if old:
        await _delete_panel(app, chat_id, old["message_id"])


async def drop_panel(app: AppContext, chat_id: int, day: date) -> None:
    """After the draw: remove the panel of the drawn lottery."""
    async with app.sessionmaker() as session:
        panel = await get_state(session, _panel_key(chat_id))
        if not panel or panel["day"] != day.isoformat():
            return
        await set_state(session, _panel_key(chat_id), None)
        await session.commit()
    await _delete_panel(app, chat_id, panel["message_id"])


async def _buy(app: AppContext, chat_id: int, user: TgUser, count: int) -> int:
    async with app.sessionmaker() as session:
        await community.touch_user(session, user)
        await ensure_active(session, chat_id, user.id, app.config.reputation)
        total = await games.buy_tickets(
            session, chat_id, user.id, _today(app), count, app.config.games.lottery, app.config.economy
        )
        await session.commit()
    return total


@router.message(Command("lottery", "ticket", "lotto"), group_only)
async def lottery_cmd(message: Message, command: CommandObject, app: AppContext) -> None:
    """`/lottery` shows the panel, `/lottery 3` buys three tickets first."""
    if count := first_int(command.args):
        try:
            await _buy(app, message.chat.id, message.from_user, count)
        except EconomyError as err:
            await message.reply(f"❌ {err}")
            return
    await post_panel(app, message.chat.id)
    await delete_quietly(message)


@router.callback_query(LotteryCb.filter())
async def lottery_buy(callback: CallbackQuery, callback_data: LotteryCb, app: AppContext) -> None:
    day, chat_id = _today(app), callback.message.chat.id
    if callback_data.day != day.isoformat():
        await callback.answer("Ця лотерея вже закінчилась. Нова — /lottery", show_alert=True)
        return
    try:
        total = await _buy(app, chat_id, callback.from_user, callback_data.count)
    except EconomyError as err:
        await callback.answer(alert_text(err), show_alert=True)
        return
    await callback.answer(f"🎟 +{callback_data.count}. У тебе на сьогодні: {total}")
    try:
        await callback.message.edit_text(await panel_text(app, chat_id, day), reply_markup=_keyboard(app, day))
    except TelegramAPIError as err:
        log.warning("Failed to update the lottery panel: %s", err)


async def remind_lottery(app: AppContext) -> None:
    """A few times a day: if somebody has bought tickets, invite the others."""
    for chat_id in app.settings.chats:
        if chat_id >= 0:
            continue
        async with app.sessionmaker() as session:
            state = await games.lottery_state(session, chat_id, _today(app), app.config.games.lottery)
        if not state.tickets:
            continue
        try:
            await post_panel(app, chat_id, "⏰ <b>Сьогодні лотерея, приєднуйся!</b>")
        except TelegramAPIError as err:
            log.warning("Failed to remind about the lottery in %s: %s", chat_id, err)
