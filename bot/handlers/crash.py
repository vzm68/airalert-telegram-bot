"""/crash: a shared rocket in one message. Everybody bets, then takes the money before it explodes.

The multiplier grows only after Telegram has accepted the previous edit, so when the chat is flooded
the rocket just climbs slower: nobody loses on a multiplier that was never shown.
"""

from __future__ import annotations

import asyncio
import html
import logging
from dataclasses import dataclass
from datetime import UTC, datetime

from aiogram import Bot, F, Router
from aiogram.exceptions import TelegramAPIError
from aiogram.filters import Command
from aiogram.filters.callback_data import CallbackData
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message
from aiogram.types import User as TgUser
from sqlalchemy.ext.asyncio import AsyncSession

from bot.context import AppContext
from bot.db.models import CrashRound
from bot.filters import AllowedCallback
from bot.handlers.games import alert_text, delete_quietly, run_background
from bot.handlers.roulette import _check_player, _is_nearby
from bot.services import bank, crash, games
from bot.services.community import EconomyError, as_utc, money

log = logging.getLogger(__name__)
router = Router(name="crash")
router.callback_query.filter(AllowedCallback())
group_only = F.chat.type.in_({"group", "supergroup"})


@dataclass(slots=True)
class Flight:
    reached: int  # the last step before the explosion
    top: int  # everybody is paid here
    step: int = 0  # what the chat sees


_lock = asyncio.Lock()  # bets, taps and the explosion must not overlap
_flights: dict[int, Flight] = {}  # round -> its flight, while it lasts
_dirty: set[int] = set()  # rounds with new bets, redrawn by the job


class CrashCb(CallbackData, prefix="cr"):
    action: str  # bet | back | start | take | wait | new | close
    round_id: int
    amount: int = 0


# ------------------------------------------------------------------ rendering


def _markup(round_id: int, *rows: list[tuple[str, str, int]]) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text=text, callback_data=CrashCb(action=action, round_id=round_id, amount=amount).pack()
                )
                for text, action, amount in row
            ]
            for row in rows
        ]
    )


def _betting_keyboard(round_id: int, app: AppContext) -> InlineKeyboardMarkup:
    return _markup(
        round_id,
        [(f"🪙 {c}", "bet", c) for c in app.config.games.crash.chips],
        [("↩️ Забрати ставку", "back", 0), ("🚀 Запуск", "start", 0)],
    )


def _finished_keyboard(round_id: int, again: bool = True) -> InlineKeyboardMarkup:
    return _markup(round_id, [*([("🔄 Новий раунд", "new", 0)] if again else []), ("✖️ Закрити", "close", 0)])


def _name(p: crash.Player) -> str:
    return f"<b>{html.escape(p.user.display_name)}</b>"


async def _table_text(session: AsyncSession, rnd: CrashRound, app: AppContext) -> str:
    cfg, table = app.config.games.crash, await crash.players(session, rnd.id)
    closes = as_utc(rnd.closes_at).astimezone(app.config.tz)
    left = max(0, round((closes - datetime.now(UTC)).total_seconds()))
    blocks = [f"🚀 <b>Краш</b> · ставки до {closes:%H:%M:%S} (ще {left} с)"]
    if table:
        total = sum(p.amount for p in table)
        top = crash.ceiling(total, await bank.balance(session, rnd.chat_id), cfg)
        blocks.append("\n".join(f"👤 {_name(p)}: {p.amount}" for p in table))
        blocks.append(f"На борту: <b>{money(total, app.config.economy)}</b> · стеля раунду <b>{crash.label(top)}</b>")
    else:
        blocks.append(
            "Ракета злітає, множник росте. Забери гроші, доки вона не вибухнула 💥\nСтавте, грати можуть усі!"
        )
    if past := await crash.history(session, rnd.chat_id):
        blocks.append(_history_text(past))
    return "\n\n".join(blocks)


def _history_text(past: list[int]) -> str:
    return "Останні: " + " · ".join(crash.label(s) for s in past)


def _flight_text(flight: Flight, table: list[crash.Player]) -> str:
    lines = [
        f"✅ {_name(p)}: забрав(ла) {crash.payout(p.amount, p.step)} на {crash.label(p.step)}"
        if p.step is not None
        else f"🧑‍🚀 {_name(p)}: {p.amount}" + (f" → {crash.payout(p.amount, flight.step)}" if flight.step else "")
        for p in table
    ]
    title = f"🚀 <b>{crash.label(flight.step)}</b>" if flight.step else "🚀 <b>Злітаємо…</b>"
    return f"{title} · стеля {crash.label(flight.top)}\n\n" + "\n".join(lines)


def _flight_keyboard(round_id: int, flight: Flight) -> InlineKeyboardMarkup:
    if not flight.step:
        return _markup(round_id, [("🔥 Старт…", "wait", 0)])
    return _markup(round_id, [(f"💰 Забрати {crash.label(flight.step)}", "take", 0)])


def _result_text(
    flight: Flight, table: list[crash.Player], change: int, past: list[int], landed: bool, app: AppContext
) -> str:
    everybody_out = not landed and all(p.step is not None for p in table)
    if landed:
        title = f"🌕 <b>Стеля {crash.label(flight.top)}!</b> Усі, хто був на борту, забирають виграш"
    elif everybody_out:
        title = f"🪂 <b>Усі встигли!</b> Ракета вибухнула б після {crash.label(flight.reached)}"
        if flight.reached >= flight.top:
            title = f"🪂 <b>Усі встигли!</b> Ракета долетіла б до стелі {crash.label(flight.top)}"
    else:
        title = f"💥 <b>Краш після {crash.label(flight.step)}</b>" if flight.step else "💥 <b>Краш на старті</b>"
    lines = []
    for p in sorted(table, key=lambda p: p.won - p.amount, reverse=True):
        at = f" · {crash.label(p.step)}" if p.step is not None else ""
        lines.append(f"{'🎉' if p.won else '💸'} {_name(p)}: {games.outcome(p.amount, p.won)}{at}")
    blocks = [title, "\n".join(lines)]
    if line := bank.game_line(sum(p.won - p.amount for p in table), change):
        blocks.append(line)
    if past:
        blocks.append(_history_text(past))
    return "\n\n".join(blocks)


async def _edit(bot: Bot, rnd: CrashRound, text: str, kb: InlineKeyboardMarkup) -> bool:
    if not rnd.message_id:
        return False
    try:
        await bot.edit_message_text(text, chat_id=rnd.chat_id, message_id=rnd.message_id, reply_markup=kb)
        return True
    except TelegramAPIError as err:
        log.warning("Failed to update the crash table: %s", err)
        return False


# ------------------------------------------------------------------ opening


async def _show_table(bot: Bot, app: AppContext, round_id: int, reuse: int | None = None) -> None:
    """Put the table at the bottom of the chat (or into message `reuse`), dropping its previous copy."""
    async with app.sessionmaker() as session:
        rnd = await session.get(CrashRound, round_id)
        text, kb, old = await _table_text(session, rnd, app), _betting_keyboard(round_id, app), rnd.message_id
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
    cfg = app.config.games.crash
    if not cfg.enabled:
        raise EconomyError("Гра зараз на доопрацюванні 🛠")
    async with app.sessionmaker() as session:
        await _check_player(session, chat_id, user, app)
        rnd = await crash.active_round(session, chat_id)
        if rnd is not None and rnd.phase == crash.FLYING:
            raise EconomyError("Ракета вже летить, зачекай на наступну")
        created = rnd is None
        if created:
            rnd = await crash.open_round(session, chat_id, user.id, datetime.now(UTC), cfg)
        await session.commit()
        return rnd.id, created


async def open_table(bot: Bot, app: AppContext, chat_id: int, user: TgUser) -> None:
    """Open a table, or bring the current one to the bottom of the chat. Raises EconomyError."""
    async with _lock:
        round_id, _ = await _open(app, chat_id, user)
        await _show_table(bot, app, round_id)


@router.message(Command("crash"), group_only, flags={"throttle": 5})
async def crash_cmd(message: Message, app: AppContext) -> None:
    try:
        await open_table(message.bot, app, message.chat.id, message.from_user)
    except EconomyError as err:
        await message.reply(f"❌ {err}")
        return
    await delete_quietly(message)


# ------------------------------------------------------------------ buttons


async def _new_round(callback: CallbackQuery, app: AppContext, old_round_id: int) -> str:
    msg = callback.message
    async with _lock:
        round_id, created = await _open(app, msg.chat.id, callback.from_user)
        if not created:
            return "Ракета вже чекає, шукай нижче 👇"
        nearby = await _is_nearby(app, msg.chat.id, msg.message_id)
        await _show_table(callback.bot, app, round_id, reuse=msg.message_id if nearby else None)
    if not nearby:
        try:
            await msg.edit_reply_markup(reply_markup=_finished_keyboard(old_round_id, again=False))
        except TelegramAPIError:
            pass
    return "Приймаю ставки!"


async def _close_result(callback: CallbackQuery, app: AppContext) -> str:
    msg = callback.message
    async with _lock:
        async with app.sessionmaker() as session:
            rnd = await crash.active_round(session, msg.chat.id)
        if rnd is not None and rnd.message_id == msg.message_id:  # a new round has just reused this message
            return "Тут уже йде новий раунд"
        await delete_quietly(msg)
    return "Закрито"


async def _take(app: AppContext, chat_id: int, round_id: int, user: TgUser) -> str:
    async with _lock, app.sessionmaker() as session:
        rnd, flight = await session.get(CrashRound, round_id), _flights.get(round_id)
        if rnd is None or rnd.chat_id != chat_id or rnd.phase != crash.FLYING or flight is None or not flight.step:
            raise EconomyError("Не встиг(ла), ракета вже вибухнула 💥")
        won, step = await crash.cash_out(session, rnd, user.id, flight.step), flight.step
        await session.commit()
    return f"💰 {won} на {crash.label(step)}! Зарахую після раунду"


@router.callback_query(CrashCb.filter())
async def crash_button(callback: CallbackQuery, callback_data: CrashCb, app: AppContext) -> None:
    eco, user = app.config.economy, callback.from_user
    chat_id, action, round_id = callback.message.chat.id, callback_data.action, callback_data.round_id
    alert = False
    try:
        if action == "wait":
            answer = "Ракета розганяється, зараз можна буде забирати"
        elif action == "close":
            answer = await _close_result(callback, app)
        elif action == "new":
            answer = await _new_round(callback, app, round_id)
        elif action == "take":
            answer = await _take(app, chat_id, round_id, user)
        else:
            async with _lock, app.sessionmaker() as session:
                await _check_player(session, chat_id, user, app)
                now, rnd = datetime.now(UTC), await session.get(CrashRound, round_id)
                if rnd is None or rnd.chat_id != chat_id or rnd.phase == crash.DONE:
                    raise EconomyError("Цей раунд уже зіграно")
                if action == "bet":
                    total = await crash.place_bet(
                        session, rnd, user.id, callback_data.amount, now, app.config.games.crash, eco
                    )
                    answer = f"✅ Твоя ставка: {total}"
                elif action == "back":
                    back = await crash.take_back(session, rnd, user.id, now, eco)
                    answer = f"↩️ Повернуто {money(back, eco)}" if back else "Ти ще нічого не ставив(ла)"
                else:  # start now
                    if rnd.phase != crash.BETTING:
                        raise EconomyError("Ракета вже летить")
                    if user.id != rnd.opener_id:
                        raise EconomyError("Достроково запускає лише той, хто відкрив стіл")
                    if not await crash.players(session, rnd.id):
                        raise EconomyError("Спершу зробіть ставки")
                    rnd.closes_at = now
                    answer = "Поїхали! 🚀"
                await session.commit()
                _dirty.add(rnd.id)
    except EconomyError as err:
        answer, alert = alert_text(err), action != "take"  # a window would hide the rocket
    try:
        await callback.answer(answer, show_alert=alert)
    except TelegramAPIError as err:  # the tap is counted anyway
        log.warning("Can't answer a tap: %s", err)


# ------------------------------------------------------------------ job


async def crash_tick(app: AppContext) -> None:
    """Every couple of seconds: launch the rounds whose time is up, redraw the tables with new bets."""
    async with app.sessionmaker() as session:
        rounds = await crash.unfinished(session)
    now = datetime.now(UTC)
    for rnd in rounds:
        if rnd.phase == crash.FLYING and rnd.id not in _flights:
            await _interrupted(app, rnd.id)
        elif rnd.phase == crash.BETTING and as_utc(rnd.closes_at) <= now:
            await _launch(app, rnd.id)
    while _dirty:
        round_id = _dirty.pop()
        async with app.sessionmaker() as session:
            rnd = await session.get(CrashRound, round_id)
            if rnd is None or rnd.phase != crash.BETTING:
                continue
            text = await _table_text(session, rnd, app)
        await _edit(app.bot, rnd, text, _betting_keyboard(round_id, app))


async def _interrupted(app: AppContext, round_id: int) -> None:
    """The flight was cut off, e.g. by a restart: the bets still on board go back."""
    async with _lock, app.sessionmaker() as session:
        rnd = await session.get(CrashRound, round_id)
        if rnd.phase != crash.FLYING:  # it has just finished by itself
            return
        table, _ = await crash.settle(session, rnd, app.config.economy, refund=True)
        await session.commit()
    lines = "\n".join(f"{_name(p)}: +{p.won}" for p in table)
    text = f"🛠 <b>Політ перервано</b>, ставки повернуто, а забрані виграші виплачено\n\n{lines}"
    await _publish(app, rnd, text)


async def _publish(app: AppContext, rnd: CrashRound, text: str) -> None:
    kb = _finished_keyboard(rnd.id)
    if not await _edit(app.bot, rnd, text, kb):
        try:
            await app.bot.send_message(rnd.chat_id, text, reply_markup=kb)
        except TelegramAPIError as err:
            log.warning("Failed to announce a crash result: %s", err)


async def _launch(app: AppContext, round_id: int) -> None:
    async with _lock, app.sessionmaker() as session:
        rnd = await session.get(CrashRound, round_id)
        if rnd.phase != crash.BETTING or as_utc(rnd.closes_at) > datetime.now(UTC):  # prolonged by a new player
            return
        if not await crash.players(session, round_id):
            await crash.settle(session, rnd, app.config.economy)
            await session.commit()
        else:
            _flights[round_id] = Flight(*await crash.launch(session, rnd, app.config.games.crash))
            try:
                await session.commit()
            except BaseException:
                del _flights[round_id]
                raise
    if round_id in _flights:
        run_background(_fly(app, rnd, _flights[round_id]))
    else:
        await _edit(
            app.bot, rnd, "🚀 <b>Краш</b>\n\nНіхто не поставив, ракета лишилась на землі", _finished_keyboard(round_id)
        )


async def _fly(app: AppContext, rnd: CrashRound, flight: Flight) -> None:
    try:
        while True:
            async with app.sessionmaker() as session:
                table = await crash.players(session, rnd.id)
            shown = await _edit(app.bot, rnd, _flight_text(flight, table), _flight_keyboard(rnd.id, flight))
            if not shown:  # nobody can see the rocket or tap: the job gives the bets back
                return
            await asyncio.sleep(app.config.games.crash.step_seconds)
            async with _lock, app.sessionmaker() as session:
                table = await crash.players(session, rnd.id)
                out = all(p.step is not None for p in table)
                landed = not out and flight.step == flight.top
                if not out and not landed and flight.step < flight.reached:
                    flight.step += 1
                    continue
                rnd = await session.get(CrashRound, rnd.id)
                past = await crash.history(session, rnd.chat_id)
                table, change = await crash.settle(
                    session, rnd, app.config.economy, top=flight.top if landed else None
                )  # fmt: skip
                await session.commit()
            await _publish(app, rnd, _result_text(flight, table, change, past, landed, app))
            return
    finally:
        _flights.pop(rnd.id, None)
