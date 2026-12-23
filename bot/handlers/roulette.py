"""/roulette: a shared table in one message. Anyone in the chat can bet until the wheel spins."""

from __future__ import annotations

import asyncio
import html
import logging
from datetime import UTC, datetime

from aiogram import Bot, F, Router
from aiogram.exceptions import TelegramAPIError
from aiogram.filters import Command, CommandObject
from aiogram.filters.callback_data import CallbackData
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message
from aiogram.types import User as TgUser
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from bot.context import AppContext
from bot.db.models import MessageAuthor, RouletteRound
from bot.filters import AllowedCallback
from bot.handlers.games import alert_text, delete_quietly, run_background
from bot.services import bank, community, games, roulette
from bot.services.community import EconomyError, as_utc, money
from bot.services.titles import ensure_active

log = logging.getLogger(__name__)
router = Router(name="roulette")
router.callback_query.filter(AllowedCallback())
group_only = F.chat.type.in_({"group", "supergroup"})

SUSPENSE = 3.0  # seconds the wheel "spins"
NEARBY = 5  # a new round reuses the old message if at most this many messages were written after it
MAX_PLAYERS_SHOWN = 20

_lock = asyncio.Lock()  # opening, betting and closing must not overlap
_chips: dict[tuple[int, int], int] = {}  # (chat, user) -> selected chip
_dirty: set[int] = set()  # rounds whose table must be redrawn (by the job, so many taps = one edit)


class RouletteCb(CallbackData, prefix="rl"):
    action: str  # bet | chip | help | back | spin | wait | new | close
    round_id: int
    value: str = ""


# ------------------------------------------------------------------ rendering


def _keyboard(round_id: int, app: AppContext) -> InlineKeyboardMarkup:
    def button(text: str, action: str, value: str = "") -> InlineKeyboardButton:
        return InlineKeyboardButton(
            text=text, callback_data=RouletteCb(action=action, round_id=round_id, value=value).pack()
        )

    def spots(*codes: str) -> list[InlineKeyboardButton]:
        return [button(f"{roulette.label(c)} ×{roulette.multiplier(c)}", "bet", c) for c in codes]

    return InlineKeyboardMarkup(
        inline_keyboard=[
            spots("red", "black"),
            spots("even", "odd"),
            spots("low", "high"),
            spots("d1", "d2", "d3"),
            [*spots("0"), button("🔢 Число ×36", "help")],
            [button(f"🪙 {c}", "chip", str(c)) for c in app.config.games.roulette.chips],
            [button("↩️ Забрати ставки", "back"), button("🎯 Крутити", "spin")],
        ]
    )


def _finished_keyboard(round_id: int, again: bool = True) -> InlineKeyboardMarkup:
    buttons = [("🔄 Новий раунд", "new")] if again else []
    buttons.append(("✖️ Закрити", "close"))
    row = [
        InlineKeyboardButton(text=text, callback_data=RouletteCb(action=action, round_id=round_id).pack())
        for text, action in buttons
    ]
    return InlineKeyboardMarkup(inline_keyboard=[row])


def _spinning_keyboard(round_id: int) -> InlineKeyboardMarkup:
    """The table never loses its buttons, or it looks broken to somebody who opens the chat right now."""
    data = RouletteCb(action="wait", round_id=round_id).pack()
    return InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="🌀 Крутиться…", callback_data=data)]])


def _bets_text(p: roulette.Player) -> str:
    return ", ".join(f"{roulette.label(s)} — {a}" for s, a in p.bets)


def _more(total: int) -> list[str]:
    return [f"…і ще {total - MAX_PLAYERS_SHOWN}"] if total > MAX_PLAYERS_SHOWN else []


def _history_text(results: list[int]) -> str:
    return "Останні: " + " · ".join(roulette.number_label(n) for n in results) if results else ""


async def _table_text(session: AsyncSession, rnd: RouletteRound, app: AppContext) -> str:
    table = await roulette.players(session, rnd.id)
    closes = as_utc(rnd.closes_at).astimezone(app.config.tz)
    left = max(0, round((closes - datetime.now(UTC)).total_seconds()))
    blocks = [f"🎯 <b>Рулетка</b> · ставки до {closes:%H:%M:%S} (ще {left} с)"]
    if table:
        lines = [f"👤 <b>{html.escape(p.user.display_name)}</b>: {_bets_text(p)}" for p in table[:MAX_PLAYERS_SHOWN]]
        blocks.append("\n".join(lines + _more(len(table))))
        blocks.append(f"На столі: <b>{money(sum(p.staked for p in table), app.config.economy)}</b>")
    else:
        blocks.append("Стіл порожній. Вибери фішку 🪙 і тисни, на що ставиш — грати можуть усі!")
    if past := _history_text(await roulette.history(session, rnd.chat_id)):
        blocks.append(past)
    return "\n\n".join(blocks)


def _result_text(
    rnd: RouletteRound, table: list[roulette.Player], change: int, past: list[int], app: AppContext
) -> str:
    eco = app.config.economy
    lines = []
    for p in sorted(table, key=lambda p: p.won(rnd.result) - p.staked, reverse=True)[:MAX_PLAYERS_SHOWN]:
        net = p.won(rnd.result) - p.staked
        icon = "🎉" if net > 0 else "😮‍💨" if net == 0 else "💸"
        bets = _bets_text(p) if len(p.bets) > 1 else roulette.label(p.bets[0][0])
        result = games.outcome(p.staked, p.won(rnd.result))
        lines.append(f"{icon} <b>{html.escape(p.user.display_name)}</b>: {result} · {bets}")
    blocks = [f"🎯 Випало <b>{roulette.number_label(rnd.result)}</b>", "\n".join(lines + _more(len(table)))]
    won = sum(p.won(rnd.result) for p in table)
    totals = f"Ставок на {money(sum(p.staked for p in table), eco)}, виплачено {money(won, eco)}"
    if line := bank.game_line(won - sum(p.staked for p in table), change):
        totals += f"\n{line}"
    blocks.append(totals)
    if past:
        blocks.append(_history_text(past))
    return "\n\n".join(blocks)


async def _edit(bot: Bot, rnd: RouletteRound, text: str, kb: InlineKeyboardMarkup | None = None) -> bool:
    if not rnd.message_id:
        return False
    try:
        await bot.edit_message_text(text, chat_id=rnd.chat_id, message_id=rnd.message_id, reply_markup=kb)
        return True
    except TelegramAPIError as err:
        log.warning("Failed to update the roulette table: %s", err)
        return False


# ------------------------------------------------------------------ opening


async def _check_player(session: AsyncSession, chat_id: int, user: TgUser, app: AppContext) -> None:
    await community.touch_user(session, user)
    await ensure_active(session, chat_id, user.id, app.config.reputation)


async def _show_table(bot: Bot, app: AppContext, round_id: int, reuse: int | None = None) -> None:
    """Put the table at the bottom of the chat (or into message `reuse`), dropping its previous copy."""
    async with app.sessionmaker() as session:
        rnd = await session.get(RouletteRound, round_id)
        text, kb, old = await _table_text(session, rnd, app), _keyboard(round_id, app), rnd.message_id
        if reuse:
            rnd.message_id = reuse
            if not await _edit(bot, rnd, text, kb):
                reuse = None
        if not reuse:
            rnd.message_id = (await bot.send_message(rnd.chat_id, text, reply_markup=kb)).message_id
        chat_id = rnd.chat_id
        await session.commit()
    if old:
        try:
            await bot.delete_message(chat_id, old)
        except TelegramAPIError:
            pass


async def _open(app: AppContext, chat_id: int, user: TgUser) -> tuple[int, bool]:
    """(round id, created). Call under the lock."""
    async with app.sessionmaker() as session:
        await _check_player(session, chat_id, user, app)
        rnd = await roulette.active_round(session, chat_id)
        created = rnd is None
        if created:
            rnd = await roulette.open_round(session, chat_id, user.id, datetime.now(UTC), app.config.games.roulette)
        await session.commit()
        return rnd.id, created


async def open_table(bot: Bot, app: AppContext, chat_id: int, user: TgUser) -> None:
    """Open a table, or bring the current one to the bottom of the chat. Raises EconomyError."""
    async with _lock:
        round_id, _ = await _open(app, chat_id, user)
        await _show_table(bot, app, round_id)


@router.message(Command("roulette", "rl"), group_only, flags={"throttle": 5})
async def roulette_cmd(message: Message, app: AppContext) -> None:
    try:
        await open_table(message.bot, app, message.chat.id, message.from_user)
    except EconomyError as err:
        await message.reply(f"❌ {err}")
        return
    await delete_quietly(message)


@router.message(Command("bet"), group_only)
async def bet_cmd(message: Message, command: CommandObject, app: AppContext) -> None:
    """`/bet 17 5`: the only way to bet on a number; opens a table if there is none."""
    cfg, eco, user = app.config.games.roulette, app.config.economy, message.from_user
    try:
        spots, amount = roulette.parse_bet(command.args)
        async with _lock, app.sessionmaker() as session:
            await _check_player(session, message.chat.id, user, app)
            now = datetime.now(UTC)
            rnd = await roulette.active_round(session, message.chat.id)
            created = rnd is None
            if created:
                rnd = await roulette.open_round(session, message.chat.id, user.id, now, cfg)
            await roulette.place_bets(session, rnd, user.id, spots, amount, now, cfg, eco)
            await session.commit()
            if created:
                await _show_table(message.bot, app, rnd.id)
            else:
                _dirty.add(rnd.id)
    except EconomyError as err:
        await message.reply(f"❌ {err}")
        return
    await delete_quietly(message)


# ------------------------------------------------------------------ buttons


async def _is_nearby(app: AppContext, chat_id: int, message_id: int) -> bool:
    async with app.sessionmaker() as session:
        latest = await session.scalar(
            select(func.max(MessageAuthor.message_id)).where(MessageAuthor.chat_id == chat_id)
        )
    return (latest or 0) - message_id <= NEARBY


async def _new_round(callback: CallbackQuery, app: AppContext, old_round_id: int) -> str:
    msg = callback.message
    async with _lock:
        round_id, created = await _open(app, msg.chat.id, callback.from_user)
        if not created:
            return "Стіл уже відкрито — шукай нижче 👇"
        # everybody has to see the table: far from the end of the chat it is sent as a new message
        nearby = await _is_nearby(app, msg.chat.id, msg.message_id)
        await _show_table(callback.bot, app, round_id, reuse=msg.message_id if nearby else None)
    if not nearby:
        try:
            await msg.edit_reply_markup(reply_markup=_finished_keyboard(old_round_id, again=False))
        except TelegramAPIError:
            pass
    return "Стіл відкрито!"


async def _close_result(callback: CallbackQuery, app: AppContext) -> str:
    """Delete a finished table. Anyone may do it: the money is settled already."""
    msg = callback.message
    async with _lock:
        async with app.sessionmaker() as session:
            rnd = await roulette.active_round(session, msg.chat.id)
        if rnd is not None and rnd.message_id == msg.message_id:  # a new round has just reused this message
            return "Тут уже йде новий раунд"
        try:
            await callback.bot.delete_message(msg.chat.id, msg.message_id)
        except TelegramAPIError as err:
            log.warning("Can't delete a roulette result: %s", err)
            return "Не вдалося видалити повідомлення"
    return "Закрито"


@router.callback_query(RouletteCb.filter())
async def roulette_button(callback: CallbackQuery, callback_data: RouletteCb, app: AppContext) -> None:
    cfg, eco, user = app.config.games.roulette, app.config.economy, callback.from_user
    chat_id, action, value = callback.message.chat.id, callback_data.action, callback_data.value
    key = (chat_id, user.id)
    if action == "wait":
        await callback.answer("Ставки закрито, зараз буде результат")
        return
    if action == "help":
        await callback.answer(
            "Ставка на число — командою:\n/bet 17 5 — 5 на 17\n/bet 7 17 5 — по 5 на 7 і 17\n"
            f"Максимум {cfg.max_number_bet} на число",
            show_alert=True,
        )
        return
    if action == "chip":
        _chips[key] = int(value)
        await callback.answer(f"🪙 Твоя фішка: {value}")
        return
    if action == "close":
        await callback.answer(await _close_result(callback, app))
        return
    try:
        if action == "new":
            await callback.answer(await _new_round(callback, app, callback_data.round_id))
            return
        async with _lock, app.sessionmaker() as session:
            await _check_player(session, chat_id, user, app)
            now = datetime.now(UTC)
            rnd = await session.get(RouletteRound, callback_data.round_id)
            if rnd is None or rnd.chat_id != chat_id or rnd.finished:
                raise EconomyError("Цей раунд уже зіграно")
            if action == "bet":
                chip = _chips.get(key, cfg.chips[0])
                total = await roulette.place_bets(session, rnd, user.id, [value], chip, now, cfg, eco)
                answer = f"✅ {chip} на {roulette.label(value)}. Разом: {total}"
            elif action == "back":
                total = await roulette.take_back(session, rnd, user.id, now, eco)
                answer = f"↩️ Повернуто {money(total, eco)}" if total else "Ти ще нічого не ставив(ла)"
            else:  # spin now
                if user.id != rnd.opener_id:
                    raise EconomyError("Достроково крутить лише той, хто відкрив стіл")
                if not await roulette.players(session, rnd.id):
                    raise EconomyError("Спершу зробіть ставки")
                rnd.closes_at = now
                answer = "Ставки зроблено, ставок більше немає!"
            await session.commit()
            _dirty.add(rnd.id)
    except EconomyError as err:
        await callback.answer(alert_text(err), show_alert=True)
        return
    await callback.answer(answer)


# ------------------------------------------------------------------ job


async def roulette_tick(app: AppContext) -> None:
    """Every couple of seconds: spin the rounds whose time is up, redraw the tables with new bets."""
    async with app.sessionmaker() as session:
        due = [r.id for r in await roulette.due_rounds(session, datetime.now(UTC))]
    for round_id in due:
        await _finish(app, round_id)
    while _dirty:
        round_id = _dirty.pop()
        async with app.sessionmaker() as session:
            rnd = await session.get(RouletteRound, round_id)
            if rnd is None or rnd.finished:
                continue
            text = await _table_text(session, rnd, app)
        await _edit(app.bot, rnd, text, _keyboard(round_id, app))


async def _finish(app: AppContext, round_id: int) -> None:
    async with _lock, app.sessionmaker() as session:
        rnd = await session.get(RouletteRound, round_id)
        past = await roulette.history(session, rnd.chat_id)
        table, change = await roulette.settle(session, rnd, app.config.economy)
        await session.commit()
    kb = _finished_keyboard(round_id)
    if not table:
        await _edit(app.bot, rnd, "🎯 <b>Рулетка</b>\n\nНіхто не поставив — стіл закрито", kb)
        return
    # the money is settled already, the rest is only the show; don't hold up the job
    run_background(_show_result(app, rnd, table, change, past))


async def _show_result(
    app: AppContext, rnd: RouletteRound, table: list[roulette.Player], change: int, past: list[int]
) -> None:
    kb = _finished_keyboard(rnd.id)
    await _edit(
        app.bot,
        rnd,
        "🎯 <b>Рулетка</b>\n\nСтавки зроблено, ставок більше немає.\nКолесо крутиться… 🌀",
        _spinning_keyboard(rnd.id),
    )
    await asyncio.sleep(SUSPENSE)
    text = _result_text(rnd, table, change, past, app)
    if not await _edit(app.bot, rnd, text, kb):
        try:
            await app.bot.send_message(rnd.chat_id, text, reply_markup=kb)
        except TelegramAPIError as err:
            log.warning("Failed to announce a roulette result: %s", err)
