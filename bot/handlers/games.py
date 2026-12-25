"""Kalet games: /slot, /duel."""

from __future__ import annotations

import asyncio
import html
import logging
import re
import time
import uuid
from collections.abc import Coroutine
from dataclasses import dataclass, field

from aiogram import Bot, F, Router
from aiogram.exceptions import TelegramAPIError
from aiogram.filters import Command, CommandObject
from aiogram.filters.callback_data import CallbackData
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message
from aiogram.types import User as TgUser

from bot.context import AppContext
from bot.filters import AllowedCallback
from bot.handlers.community import resolve_target
from bot.services import bank, community, games
from bot.services.community import EconomyError, currency_name, money
from bot.services.titles import ensure_active
from bot.utils import mention, tg_name, visible_name

log = logging.getLogger(__name__)
router = Router(name="games")
router.callback_query.filter(AllowedCallback())
group_only = F.chat.type.in_({"group", "supergroup"})

DUEL_SUSPENSE = 2.0  # seconds between "rolling" and the result
TAG_RE = re.compile(r"<[^>]+>")

_background: set[asyncio.Task] = set()  # keep references so tasks aren't garbage-collected


def run_background(coro: Coroutine) -> None:
    task = asyncio.create_task(coro)
    _background.add(task)
    task.add_done_callback(_background.discard)


def alert_text(err: Exception) -> str:
    """Callback alerts are plain text, up to 200 characters."""
    return html.unescape(TAG_RE.sub("", f"❌ {err}"))[:200]


async def delete_quietly(message: Message) -> None:
    try:
        await message.delete()
    except TelegramAPIError:  # no admin rights or already gone
        pass


def first_int(args: str | None) -> int | None:
    return next((int(a) for a in (args or "").split() if a.isdigit()), None)


# ------------------------------------------------------------------ slot


class SlotCb(CallbackData, prefix="slot"):
    action: str  # spin | less | more | close
    user_id: int
    bet: int  # lets a panel keep working after a restart


@dataclass
class SlotPanel:
    chat_id: int
    user_id: int
    name: str
    bet: int
    message_id: int = 0
    spins: int = 0
    net: int = 0
    balance: int = 0
    result: str = ""  # the last spin
    last_spin: float = float("-inf")
    touched: float = field(default_factory=time.monotonic)
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)

    @property
    def key(self) -> tuple[int, int]:
        return self.chat_id, self.user_id


SLOTS: dict[tuple[int, int], SlotPanel] = {}  # one panel per member per chat


def _slot_text(p: SlotPanel, app: AppContext) -> str:
    eco, cfg = app.config.economy, app.config.games.slot
    body = p.result or (f"7️⃣7️⃣7️⃣ ×{cfg.jackpot} · три однакові ×{cfg.triple} · пара ×{cfg.pair}")
    text = f"🎰 <b>{html.escape(p.name)}</b> · ставка {money(p.bet, eco)}\n\n{body}\n\nБаланс: {money(p.balance, eco)}"
    if p.spins:
        text += f"\nСпінів: {p.spins} · за гру: {p.net:+d}"
    return text


def _slot_keyboard(p: SlotPanel) -> InlineKeyboardMarkup:
    def button(text: str, action: str) -> InlineKeyboardButton:
        return InlineKeyboardButton(text=text, callback_data=SlotCb(action=action, user_id=p.user_id, bet=p.bet).pack())

    return InlineKeyboardMarkup(
        inline_keyboard=[
            [button(f"🎰 Крутити ({p.bet})", "spin")],
            [button("➖", "less"), button("➕", "more"), button("✖️ Закрити", "close")],
        ]
    )


async def _slot_spin(p: SlotPanel, app: AppContext) -> bool:
    """Play one spin: bet and win are one transaction. Returns True on a jackpot."""
    eco, cfg = app.config.economy, app.config.games.slot
    games.check_bet(p.bet, cfg.min_bet, cfg.max_bet, eco)
    value = games.slot_spin()
    mult, label = games.slot_multiplier(value, cfg)
    win = p.bet * mult
    async with app.sessionmaker() as session:
        await ensure_active(session, p.chat_id, p.user_id, app.config.reputation)
        member = await games.take_bet(session, p.chat_id, p.user_id, p.bet, "slot_bet", eco)
        if win:
            member = await community.change_balance(
                session, p.chat_id, p.user_id, win, "slot_win", start_balance=eco.start_balance
            )
        await bank.settle_game(session, p.chat_id, win - p.bet)
        p.balance = member.balance
        await session.commit()
    p.spins += 1
    p.net += win - p.bet
    p.last_spin = time.monotonic()
    if mult > 1:
        outcome = f"🎉 <b>{label.upper()}!</b> +{money(win, eco)}"
    elif mult == 1:
        outcome = f"😮‍💨 {label.capitalize()} — ставка повернулась"
    else:
        outcome = f"💸 {label.capitalize()}… −{money(p.bet, eco)}"
    p.result = f"{games.slot_line(value)}\n{outcome}"
    return label == games.JACKPOT


async def _slot_show(bot: Bot, p: SlotPanel, app: AppContext) -> None:
    try:
        await bot.edit_message_text(
            _slot_text(p, app), chat_id=p.chat_id, message_id=p.message_id, reply_markup=_slot_keyboard(p)
        )
    except TelegramAPIError as err:  # the spin is already paid out, only the picture is stale
        log.warning("Failed to update a slot panel: %s", err)


async def _announce_jackpot(bot: Bot, p: SlotPanel, app: AppContext) -> None:
    win = p.bet * app.config.games.slot.jackpot
    try:
        await bot.send_message(
            p.chat_id,
            f"🎰 7️⃣7️⃣7️⃣ <b>ДЖЕКПОТ!</b> {mention(p.user_id, p.name)} виграє <b>{money(win, app.config.economy)}</b>",
        )
    except TelegramAPIError as err:
        log.warning("Failed to announce a jackpot: %s", err)


async def _slot_close(bot: Bot, p: SlotPanel, app: AppContext) -> None:
    """Leave a one-line summary, or nothing if the member never played."""
    if SLOTS.get(p.key) is p:
        del SLOTS[p.key]
    try:
        if not p.spins:
            await bot.delete_message(p.chat_id, p.message_id)
            return
        await bot.edit_message_text(
            f"🎰 <b>{html.escape(p.name)}</b> награвся: спінів {p.spins}, за гру {p.net:+d} · "
            f"баланс {money(p.balance, app.config.economy)}",
            chat_id=p.chat_id,
            message_id=p.message_id,
        )
        app.cleaner.later(p.chat_id, p.message_id, app.config.cleanup.tables)
    except TelegramAPIError as err:
        log.warning("Failed to close a slot panel: %s", err)


async def _slot_watch(bot: Bot, p: SlotPanel, app: AppContext) -> None:
    idle = app.config.games.slot.idle_seconds
    while SLOTS.get(p.key) is p:
        left = p.touched + idle - time.monotonic()
        if left > 0:
            await asyncio.sleep(left)
            continue
        async with p.lock:
            if SLOTS.get(p.key) is p and p.touched + idle <= time.monotonic():
                await _slot_close(bot, p, app)


def panel_name(user: TgUser) -> str:
    return visible_name(user.id, user.username, user.first_name)


async def open_slot(bot: Bot, app: AppContext, chat_id: int, user: TgUser, bet: int | None) -> None:
    """Send the member's panel; with a bet it is spun once at once. Raises EconomyError."""
    eco, cfg = app.config.economy, app.config.games.slot
    old = SLOTS.get((chat_id, user.id))
    panel = SlotPanel(chat_id, user.id, panel_name(user), cfg.min_bet if bet is None else bet)
    jackpot = False
    games.check_bet(panel.bet, cfg.min_bet, cfg.max_bet, eco)
    async with app.sessionmaker() as session:
        await community.touch_user(session, user)
        await ensure_active(session, chat_id, user.id, app.config.reputation)
        member = await community.ensure_member(session, chat_id, user.id, eco.start_balance)
        panel.balance = member.balance
        await session.commit()
    if bet is not None:
        jackpot = await _slot_spin(panel, app)

    sent = await bot.send_message(chat_id, _slot_text(panel, app), reply_markup=_slot_keyboard(panel))
    panel.message_id = sent.message_id
    SLOTS[panel.key] = panel
    run_background(_slot_watch(bot, panel, app))
    if old:
        async with old.lock:
            await _slot_close(bot, old, app)
    if jackpot:
        await _announce_jackpot(bot, panel, app)


@router.message(Command("slot", "spin"), group_only, flags={"throttle": 4})
async def slot_cmd(message: Message, command: CommandObject, app: AppContext) -> None:
    """`/slot 5` opens the panel and spins once, `/slot` just opens it."""
    try:
        await open_slot(message.bot, app, message.chat.id, message.from_user, first_int(command.args))
    except EconomyError as err:
        await message.reply(f"❌ {err}")
        return
    await delete_quietly(message)


@router.callback_query(SlotCb.filter())
async def slot_button(callback: CallbackQuery, callback_data: SlotCb, app: AppContext) -> None:
    cfg = app.config.games.slot
    user, msg = callback.from_user, callback.message
    if user.id != callback_data.user_id:
        await callback.answer("Це не твій автомат. Відкрий свій: /slot", show_alert=True)
        return
    panel = SLOTS.get((msg.chat.id, user.id))
    if panel is None:  # the bot was restarted: pick the panel up again
        panel = SlotPanel(msg.chat.id, user.id, panel_name(user), callback_data.bet, msg.message_id)
        SLOTS[panel.key] = panel
        run_background(_slot_watch(callback.bot, panel, app))
        async with app.sessionmaker() as session:
            member = await community.ensure_member(session, msg.chat.id, user.id, app.config.economy.start_balance)
            panel.balance = member.balance
            await session.commit()
    elif panel.message_id != msg.message_id:
        await callback.answer("Цей автомат уже закрито, грай на новому", show_alert=True)
        return
    if panel.lock.locked():
        await callback.answer("⏳ Ще крутиться…")
        return

    async with panel.lock:
        if SLOTS.get(panel.key) is not panel:  # closed while we were waiting
            await callback.answer()
            return
        panel.touched = time.monotonic()
        if callback_data.action == "close":
            await callback.answer()
            await _slot_close(callback.bot, panel, app)
            return
        if callback_data.action in ("less", "more"):
            bet = games.next_bet(panel.bet, 1 if callback_data.action == "more" else -1, cfg)
            if bet == panel.bet:
                await callback.answer(f"Ставка від {cfg.min_bet} до {cfg.max_bet}")
                return
            panel.bet = bet
            await callback.answer()
            await _slot_show(callback.bot, panel, app)
            return

        if time.monotonic() - panel.last_spin < cfg.spin_seconds:
            await callback.answer("⏳ Не так швидко")
            return
        try:
            jackpot = await _slot_spin(panel, app)
        except EconomyError as err:
            await callback.answer(alert_text(err), show_alert=True)
            return
        await callback.answer()
        await _slot_show(callback.bot, panel, app)
    if jackpot:
        await _announce_jackpot(callback.bot, panel, app)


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

    duel = Duel(uuid.uuid4().hex[:12], message.chat.id, user.id, tg_name(user), target[0],
                html.unescape(target[1]), bet, time.monotonic())  # fmt: skip
    DUELS[duel.id] = duel
    prize, fee = games.duel_payout(bet, cfg.fee)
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
        f"⚔️ {mention(user.id, tg_name(user))} викликає {mention(target[0], duel.target_name)} на дуель!\n"
        f"Ставка: <b>{money(bet, eco)}</b> з кожного. Переможець забирає <b>{money(prize, eco)}</b>"
        + (f" ({fee} іде в банк 🏦)" if fee else "")
        + f"\n⏳ {cfg.timeout_seconds // 60} хв на відповідь",
        reply_markup=kb,
    )
    duel.message_id = sent.message_id
    run_background(_expire_duel(message.bot, duel, cfg.timeout_seconds))
    await delete_quietly(message)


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
        await callback.message.edit_text(f"🏳️ {html.escape(tg_name(callback.from_user))} {who}")
        await callback.answer()
        return
    if uid != duel.target_id:
        await callback.answer("Прийняти може лише той, кого викликали", show_alert=True)
        return
    async with _duel_lock:
        if DUELS.pop(duel.id, None) is None:
            await callback.answer("Цей виклик уже неактуальний", show_alert=True)
            return

    eco, cfg = app.config.economy, app.config.games.duel
    rounds = games.duel_rolls()
    da, db = rounds[-1]
    winner_id = None if da == db else duel.challenger_id if da > db else duel.target_id
    prize, fee = games.duel_payout(duel.bet, cfg.fee)
    balance = 0
    # everything is settled in one transaction before the show, so a Telegram failure can't lose money
    try:
        async with app.sessionmaker() as session:
            await community.touch_user(session, callback.from_user)
            for pid in (duel.challenger_id, duel.target_id):
                name = duel.challenger_name if pid == duel.challenger_id else duel.target_name
                await ensure_active(session, duel.chat_id, pid, app.config.reputation, name)
                member = await community.ensure_member(session, duel.chat_id, pid, eco.start_balance)
                if member.balance < duel.bet:
                    raise EconomyError(f"У {name} недостатньо {currency_name(eco)} для ставки")
            if winner_id is not None:
                loser_id = duel.target_id if winner_id == duel.challenger_id else duel.challenger_id
                for pid in (duel.challenger_id, duel.target_id):
                    await games.take_bet(session, duel.chat_id, pid, duel.bet, "duel_bet", eco)
                member = await community.change_balance(
                    session, duel.chat_id, winner_id, prize, "duel_win",
                    start_balance=eco.start_balance, counterparty_id=loser_id,
                )  # fmt: skip
                balance = member.balance
                await bank.deposit(session, duel.chat_id, fee)
            await session.commit()
    except EconomyError as err:
        await callback.message.edit_text(f"❌ Дуель скасовано: {html.escape(str(err))}")
        await callback.answer()
        return

    a, b = html.escape(duel.challenger_name), html.escape(duel.target_name)
    header = f"⚔️ <b>{a}</b> проти <b>{b}</b> · ставка {money(duel.bet, eco)}"
    try:
        await callback.answer("До бою!")
        await callback.message.edit_text(f"{header}\n\n🎲 Кидаємо кубики…")
    except TelegramAPIError as err:
        log.warning("Failed to show a duel start: %s", err)
    await asyncio.sleep(DUEL_SUSPENSE)

    lines = [f"🎲 {a} <b>{x}</b> : <b>{y}</b> {b}" + (" — нічия" if x == y else "") for x, y in rounds]
    text = header + "\n\n" + "\n".join(lines) + "\n\n"
    if winner_id is None:
        text += "🤝 Три нічиї поспіль — кожен лишається при своїх"
    else:
        wname = duel.challenger_name if winner_id == duel.challenger_id else duel.target_name
        text += (
            f"🏆 {mention(winner_id, wname)} перемагає і забирає <b>{money(prize, eco)}</b>!\n"
            f"Баланс: {money(balance, eco)}" + (f" · 🏦 у банк {fee}" if fee else "")
        )
    try:
        await callback.message.edit_text(text)
    except TelegramAPIError:
        log.warning("Failed to edit a duel result, sending it instead", exc_info=True)
        try:
            await callback.bot.send_message(duel.chat_id, text)
        except TelegramAPIError as err:
            log.warning("Failed to announce a duel result: %s", err)
