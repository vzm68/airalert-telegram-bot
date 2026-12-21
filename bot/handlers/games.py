"""Kalet games: /slot, /duel, /lottery."""

from __future__ import annotations

import asyncio
import html
import logging
import time
import uuid
from dataclasses import dataclass
from datetime import datetime

from aiogram import Bot, F, Router
from aiogram.exceptions import TelegramAPIError
from aiogram.filters import Command, CommandObject
from aiogram.filters.callback_data import CallbackData
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

from bot.context import AppContext
from bot.filters import AllowedCallback
from bot.handlers.community import resolve_target
from bot.services import community, games
from bot.services.community import EconomyError, currency_name, money
from bot.services.titles import ensure_active
from bot.utils import mention

log = logging.getLogger(__name__)
router = Router(name="games")
router.callback_query.filter(AllowedCallback())
group_only = F.chat.type.in_({"group", "supergroup"})

DICE_ANIMATION = 3.5  # seconds until the dice result is visible to people


def first_int(args: str | None) -> int | None:
    return next((int(a) for a in (args or "").split() if a.isdigit()), None)


# ------------------------------------------------------------------ slot


@router.message(Command("slot", "spin"), group_only, flags={"throttle": 4})
async def slot_cmd(message: Message, command: CommandObject, app: AppContext) -> None:
    eco, cfg = app.config.economy, app.config.games.slot
    bet = first_int(command.args)
    if bet is None:
        await message.reply(
            f"🎰 <code>/slot ставка</code> ({cfg.min_bet}–{cfg.max_bet})\n"
            f"7️⃣7️⃣7️⃣ ×{cfg.jackpot} · три однакові ×{cfg.triple} · пара ×{cfg.pair}"
        )
        return
    user = message.from_user
    try:
        games.check_bet(bet, cfg.min_bet, cfg.max_bet, eco)
        async with app.sessionmaker() as session:
            await community.touch_user(session, user)
            await ensure_active(session, message.chat.id, user.id, app.config.reputation)
            await games.take_bet(session, message.chat.id, user.id, bet, "slot_bet", eco)
            await session.commit()
    except EconomyError as err:
        await message.reply(f"❌ {err}")
        return

    try:
        dice_msg = await message.reply_dice(emoji="🎰")
    except TelegramAPIError:
        async with app.sessionmaker() as session:
            await community.change_balance(session, message.chat.id, user.id, bet, "slot_refund",
                                           start_balance=eco.start_balance)  # fmt: skip
            await session.commit()
        raise
    await asyncio.sleep(DICE_ANIMATION)

    mult, label = games.slot_multiplier(dice_msg.dice.value, cfg)
    win = bet * mult
    async with app.sessionmaker() as session:
        if win:
            member = await community.change_balance(
                session, message.chat.id, user.id, win, "slot_win", start_balance=eco.start_balance
            )
        else:
            member = await community.ensure_member(session, message.chat.id, user.id, eco.start_balance)
        await session.commit()
    name = html.escape(user.first_name)
    if mult > 1:
        text = f"🎉 <b>{label.upper()}!</b> {name} виграє <b>{money(win, eco)}</b>"
    elif mult == 1:
        text = f"😮‍💨 {label.capitalize()} — {name} повертає ставку"
    else:
        text = f"💸 {label.capitalize()}… {name} −{money(bet, eco)}"
    await dice_msg.reply(f"{text}\nБаланс: {money(member.balance, eco)}")


# ------------------------------------------------------------------ duel


class DuelCb(CallbackData, prefix="duel"):
    action: str  # accept | decline
    duel_id: str


@dataclass
class Duel:
    id: str
    chat_id: int
    challenger_id: int
    challenger_name: str
    target_id: int
    target_name: str
    bet: int
    created: float
    message_id: int | None = None


DUELS: dict[str, Duel] = {}
_duel_lock = asyncio.Lock()
_background: set[asyncio.Task] = set()  # keep references so tasks aren't garbage-collected


@router.message(Command("duel"), group_only, flags={"throttle": 5})
async def duel_cmd(message: Message, command: CommandObject, app: AppContext) -> None:
    eco, cfg = app.config.economy, app.config.games.duel
    bet = first_int(command.args)
    target = await resolve_target(message, command, app)
    if bet is None or target is None:
        await message.reply(
            "⚔️ Виклик на дуель на кубиках має бути сформований краще 🎲:\n"
            "• у відповідь на повідомлення: <code>/duel 10</code>\n"
            "• або: <code>/duel @username 10</code>"
        )
        return
    user = message.from_user
    if target[0] == user.id:
        await message.reply("🪞 Дуель із самим собою завжди закінчується внічию")
        return
    try:
        games.check_bet(bet, cfg.min_bet, cfg.max_bet, eco)
        async with app.sessionmaker() as session:
            await community.touch_user(session, user)
            await ensure_active(session, message.chat.id, user.id, app.config.reputation)
            await ensure_active(session, message.chat.id, target[0], app.config.reputation, target[1])
            me = await community.ensure_member(session, message.chat.id, user.id, eco.start_balance)
            await session.commit()
        if me.balance < bet:
            raise EconomyError(f"Недостатньо коштів: на рахунку {money(me.balance, eco)}")
    except EconomyError as err:
        await message.reply(f"❌ {err}")
        return

    duel = Duel(uuid.uuid4().hex[:12], message.chat.id, user.id, user.full_name, target[0],
                html.unescape(target[1]), bet, time.monotonic())  # fmt: skip
    DUELS[duel.id] = duel
    prize, burned = games.duel_payout(bet, cfg.fee)
    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="⚔️ Прийняти", callback_data=DuelCb(action="accept", duel_id=duel.id).pack()),
                InlineKeyboardButton(
                    text="🏳️ Відмовитись", callback_data=DuelCb(action="decline", duel_id=duel.id).pack()
                ),
            ]
        ]
    )
    sent = await message.answer(
        f"⚔️ {mention(user.id, user.full_name)} викликає {mention(target[0], duel.target_name)} на дуель!\n"
        f"Ставка: <b>{money(bet, eco)}</b> з кожного. Переможець забирає <b>{money(prize, eco)}</b>"
        + (f" ({burned} згорає)" if burned else "")
        + f"\n⏳ {cfg.timeout_seconds // 60} хв на відповідь",
        reply_markup=kb,
    )
    duel.message_id = sent.message_id
    task = asyncio.create_task(_expire_duel(message.bot, duel, cfg.timeout_seconds))
    _background.add(task)
    task.add_done_callback(_background.discard)


async def _expire_duel(bot: Bot, duel: Duel, timeout: int) -> None:
    await asyncio.sleep(timeout)
    async with _duel_lock:
        if DUELS.pop(duel.id, None) is None:
            return
    try:
        await bot.edit_message_text(
            f"⌛ {html.escape(duel.target_name)} не прийняв(ла) виклик {html.escape(duel.challenger_name)}",
            chat_id=duel.chat_id, message_id=duel.message_id,
        )  # fmt: skip
    except TelegramAPIError:
        pass


@router.callback_query(DuelCb.filter())
async def duel_answer(callback: CallbackQuery, callback_data: DuelCb, app: AppContext) -> None:
    duel = DUELS.get(callback_data.duel_id)
    if duel is None:
        await callback.answer("Цей виклик уже неактуальний", show_alert=True)
        return
    uid = callback.from_user.id
    if callback_data.action == "decline":
        if uid not in (duel.target_id, duel.challenger_id):
            await callback.answer("Це не твоя дуель", show_alert=True)
            return
        DUELS.pop(duel.id, None)
        who = "скасував(ла) виклик" if uid == duel.challenger_id else "відмовляється від дуелі"
        await callback.message.edit_text(f"🏳️ {html.escape(callback.from_user.full_name)} {who}")
        await callback.answer()
        return
    if uid != duel.target_id:
        await callback.answer("Прийняти може лише той, кого викликали", show_alert=True)
        return
    async with _duel_lock:
        if DUELS.pop(duel.id, None) is None:
            await callback.answer("Цей виклик уже неактуальний", show_alert=True)
            return

    eco = app.config.economy
    try:
        async with app.sessionmaker() as session:
            await community.touch_user(session, callback.from_user)
            for pid in (duel.challenger_id, duel.target_id):
                name = duel.challenger_name if pid == duel.challenger_id else duel.target_name
                await ensure_active(session, duel.chat_id, pid, app.config.reputation, name)
                member = await community.ensure_member(session, duel.chat_id, pid, eco.start_balance)
                if member.balance < duel.bet:
                    raise EconomyError(f"У {name} недостатньо {currency_name(eco)} для ставки")
            for pid in (duel.challenger_id, duel.target_id):
                await games.take_bet(session, duel.chat_id, pid, duel.bet, "duel_bet", eco)
            await session.commit()
    except EconomyError as err:
        await callback.message.edit_text(f"❌ Дуель скасовано: {html.escape(str(err))}")
        await callback.answer()
        return

    await callback.answer("До бою!")
    try:
        await _play_duel(callback, duel, app)
    except Exception:
        # bets are already taken: never leave players without their money
        log.exception("Duel %s failed, refunding", duel.id)
        async with app.sessionmaker() as session:
            for pid in (duel.challenger_id, duel.target_id):
                await community.change_balance(session, duel.chat_id, pid, duel.bet, "duel_refund",
                                               start_balance=eco.start_balance)  # fmt: skip
            await session.commit()
        try:
            await callback.bot.send_message(duel.chat_id, "⚠️ Дуель зірвалась через збій Telegram — ставки повернуто")
        except TelegramAPIError:
            pass


async def _play_duel(callback: CallbackQuery, duel: Duel, app: AppContext) -> None:
    eco, cfg = app.config.economy, app.config.games.duel
    a, b = html.escape(duel.challenger_name), html.escape(duel.target_name)
    # as few messages as possible: groups allow only ~20 bot messages per minute
    header = (
        f"⚔️ Дуель: <b>{a}</b> проти <b>{b}</b> · ставка {money(duel.bet, eco)}\n🎲 Перший кубик — {a}, другий — {b}"
    )
    await callback.message.edit_text(header)
    bot = callback.bot
    winner_id, score = None, ""
    for _ in range(3):  # re-roll on a draw
        da = await bot.send_dice(duel.chat_id, emoji="🎲")
        db = await bot.send_dice(duel.chat_id, emoji="🎲")
        await asyncio.sleep(DICE_ANIMATION)
        score = f"{da.dice.value} : {db.dice.value}"
        if da.dice.value != db.dice.value:
            winner_id = duel.challenger_id if da.dice.value > db.dice.value else duel.target_id
            break
        header += f"\n🤝 Нічия {score}, перекидаємо!"
        await callback.message.edit_text(header)

    async with app.sessionmaker() as session:
        if winner_id is None:  # three draws in a row: refund
            for pid in (duel.challenger_id, duel.target_id):
                await community.change_balance(session, duel.chat_id, pid, duel.bet, "duel_refund",
                                               start_balance=eco.start_balance)  # fmt: skip
            await session.commit()
            await bot.send_message(duel.chat_id, "🤝 Три нічиї поспіль — ставки повернуто")
            return
        prize, burned = games.duel_payout(duel.bet, cfg.fee)
        loser_id = duel.target_id if winner_id == duel.challenger_id else duel.challenger_id
        member = await community.change_balance(session, duel.chat_id, winner_id, prize, "duel_win",
                                                start_balance=eco.start_balance, counterparty_id=loser_id)  # fmt: skip
        await session.commit()
    wname = duel.challenger_name if winner_id == duel.challenger_id else duel.target_name
    try:
        await bot.send_message(
            duel.chat_id,
            f"🏆 {mention(winner_id, wname)} перемагає ({score}) і забирає <b>{money(prize, eco)}</b>!\n"
            f"Баланс: {money(member.balance, eco)}" + (f" · 🔥 згоріло {burned}" if burned else ""),
        )
    except TelegramAPIError as err:  # prize is paid already; don't trigger a refund
        log.warning("Failed to announce duel result: %s", err)


# ------------------------------------------------------------------ lottery


@router.message(Command("lottery", "ticket", "lotto"), group_only)
async def lottery_cmd(message: Message, command: CommandObject, app: AppContext) -> None:
    eco, cfg = app.config.economy, app.config.games.lottery
    today = datetime.now(app.config.tz).date()
    count = first_int(command.args)
    user = message.from_user
    if count:
        try:
            async with app.sessionmaker() as session:
                await community.touch_user(session, user)
                await ensure_active(session, message.chat.id, user.id, app.config.reputation)
                total = await games.buy_tickets(session, message.chat.id, user.id, today, count, cfg, eco)
                await session.commit()
        except EconomyError as err:
            await message.reply(f"❌ {err}")
            return
        await message.reply(f"🎟 +{count} квит. (−{money(count * cfg.ticket_price, eco)}). У тебе на сьогодні: {total}")
        return

    async with app.sessionmaker() as session:
        state = await games.lottery_state(session, message.chat.id, today, cfg)
    mine = dict(state.entries).get(user.id, 0)
    chance = f"{mine / state.tickets:.0%}" if state.tickets else "—"
    draw = app.config.economy.rewards_time.strftime("%H:%M")
    await message.reply(
        f"🎟 <b>Лотерея дня</b>\n"
        f"Банк: <b>{money(state.pot, eco)}</b> · квитків {state.tickets} · гравців {state.players}\n"
        f"Твої квитки: {mine} (шанс {chance})\n"
        f"Переможець забирає {100 - int(cfg.fee * 100)}% банку. Розіграш о {draw}.\n\n"
        f"Купити: <code>/lottery 3</code> — квиток {money(cfg.ticket_price, eco)}"
    )
