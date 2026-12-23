"""/blackjack: a shared table in one message. Everybody plays against the dealer at the same time."""

from __future__ import annotations

import asyncio
import html
import logging
import time
from datetime import UTC, datetime

from aiogram import Bot, F, Router
from aiogram.exceptions import TelegramAPIError
from aiogram.filters import Command
from aiogram.filters.callback_data import CallbackData
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message
from aiogram.types import User as TgUser
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from bot.context import AppContext
from bot.db.models import BlackjackRound, MessageAuthor
from bot.filters import AllowedCallback
from bot.handlers.games import alert_text, delete_quietly, run_background
from bot.services import bank, blackjack, community, games
from bot.services.community import EconomyError, as_utc, money
from bot.services.titles import ensure_active

log = logging.getLogger(__name__)
router = Router(name="blackjack")
router.callback_query.filter(AllowedCallback())
group_only = F.chat.type.in_({"group", "supergroup"})

SUSPENSE = 2.0  # seconds before the dealer's cards are shown
TAP_PAUSE = 1.0  # a double tap on "Ще" must not take two cards
NEARBY = 5  # the message is reused if at most this many messages were written after it

_lock = asyncio.Lock()  # opening, betting, moves and closing must not overlap
_dirty: set[int] = set()  # rounds whose table must be redrawn (by the job, so many taps = one edit)
_last_move: dict[tuple[int, int], float] = {}  # (chat, user) -> time of the last move
_started = False  # hands in progress get their time back on the first tick after a restart


class BlackjackCb(CallbackData, prefix="bj"):
    action: str  # bet | back | deal | hit | stand | double | wait | new | close
    round_id: int
    value: int = 0


# ------------------------------------------------------------------ rendering


def _markup(round_id: int, *rows: list[tuple]) -> InlineKeyboardMarkup:
    """Rows of (text, action[, value])."""
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text=text,
                    callback_data=BlackjackCb(action=action, round_id=round_id, value=value[0] if value else 0).pack(),
                )
                for text, action, *value in row
            ]
            for row in rows
        ]
    )


def _table_keyboard(rnd: BlackjackRound, app: AppContext) -> InlineKeyboardMarkup:
    if rnd.phase == blackjack.BETTING:
        return _markup(
            rnd.id,
            [(f"🪙 +{c}", "bet", c) for c in app.config.games.blackjack.chips],
            [("↩️ Забрати ставку", "back"), ("🃏 Роздати", "deal")],
        )
    return _markup(rnd.id, [("🃏 Ще", "hit"), ("✋ Досить", "stand"), ("✖️2 Подвоїти", "double")])


def _finished_keyboard(round_id: int, again: bool = True) -> InlineKeyboardMarkup:
    return _markup(round_id, [*([("🔄 Новий раунд", "new")] if again else []), ("✖️ Закрити", "close")])


def _name(p: blackjack.Player) -> str:
    return f"<b>{html.escape(p.user.display_name)}</b>"


def _cards(cards: str) -> str:
    return f"{blackjack.cards_label(cards)} = <b>{blackjack.total(cards)}</b>"


def _status(p: blackjack.Player) -> str:
    if blackjack.is_blackjack(p.hand.cards):
        return "блекджек! 🎉"
    if blackjack.total(p.hand.cards) > 21:
        return "перебір 💥"
    return "досить ✋" if p.hand.standing else "думає 🤔"


async def _table_text(session: AsyncSession, rnd: BlackjackRound, app: AppContext) -> str:
    table = await blackjack.players(session, rnd.id)
    closes = as_utc(rnd.closes_at).astimezone(app.config.tz)
    left = max(0, round((closes - datetime.now(UTC)).total_seconds()))
    if rnd.phase == blackjack.BETTING:
        blocks = [f"🃏 <b>Блекджек</b> · ставки до {closes:%H:%M:%S} (ще {left} с)"]
        if table:
            blocks.append("\n".join(f"👤 {_name(p)}: {p.hand.bet}" for p in table))
        else:
            blocks.append("Стіл порожній. Тисни на фішку 🪙, щоб поставити — грати можуть усі, кожен проти дилера!")
        return "\n\n".join(blocks)
    return "\n\n".join(
        [
            f"🃏 <b>Блекджек</b> · ходи до {closes:%H:%M:%S} (ще {left} с)",
            f"🎩 Дилер: {blackjack.card_label(rnd.dealer[:2])} 🂠",
            "\n".join(f"👤 {_name(p)} ({p.hand.bet}): {_cards(p.hand.cards)} · {_status(p)}" for p in table),
            "Ходять усі одночасно. Хто не встиг, лишається зі своїми картами",
        ]
    )


def _result_text(rnd: BlackjackRound, table: list[blackjack.Player], change: int, app: AppContext) -> str:
    def won(p: blackjack.Player) -> int:
        return blackjack.payout(p.hand.cards, p.hand.bet, rnd.dealer)

    lines = []
    for p in sorted(table, key=lambda p: won(p) - p.hand.bet, reverse=True):
        net = won(p) - p.hand.bet
        icon = "🎉" if net > 0 else "🤝" if net == 0 else "💸"
        note = ""
        if blackjack.is_blackjack(p.hand.cards):
            note = " · блекджек!"
        elif blackjack.total(p.hand.cards) > 21:
            note = " · перебір"
        lines.append(f"{icon} {_name(p)}: {games.outcome(p.hand.bet, won(p))} · {_cards(p.hand.cards)}{note}")
    dealer = f"🎩 Дилер: {_cards(rnd.dealer)}"
    if blackjack.is_blackjack(rnd.dealer):
        dealer += " · блекджек!"
    elif blackjack.total(rnd.dealer) > 21:
        dealer += " · перебір 💥"
    eco = app.config.economy
    totals = f"Ставок на {money(sum(p.hand.bet for p in table), eco)}, виплачено {money(sum(map(won, table)), eco)}"
    if line := bank.game_line(sum(p.net(rnd.dealer) for p in table), change):
        totals += f"\n{line}"
    return "\n\n".join(["🃏 <b>Блекджек</b>", dealer, "\n".join(lines), totals])


async def _edit(bot: Bot, rnd: BlackjackRound, text: str, kb: InlineKeyboardMarkup) -> bool:
    if not rnd.message_id:
        return False
    try:
        await bot.edit_message_text(text, chat_id=rnd.chat_id, message_id=rnd.message_id, reply_markup=kb)
        return True
    except TelegramAPIError as err:
        log.warning("Failed to update the blackjack table: %s", err)
        return False


# ------------------------------------------------------------------ opening


async def _check_player(session: AsyncSession, chat_id: int, user: TgUser, app: AppContext) -> None:
    await community.touch_user(session, user)
    await ensure_active(session, chat_id, user.id, app.config.reputation)


async def _is_nearby(app: AppContext, chat_id: int, message_id: int) -> bool:
    async with app.sessionmaker() as session:
        latest = await session.scalar(
            select(func.max(MessageAuthor.message_id)).where(MessageAuthor.chat_id == chat_id)
        )
    return (latest or 0) - message_id <= NEARBY


async def _show_table(bot: Bot, app: AppContext, round_id: int, reuse: int | None = None) -> None:
    """Put the table at the bottom of the chat (or into message `reuse`), dropping its previous copy."""
    async with app.sessionmaker() as session:
        rnd = await session.get(BlackjackRound, round_id)
        text, kb, old = await _table_text(session, rnd, app), _table_keyboard(rnd, app), rnd.message_id
        if reuse:
            rnd.message_id = reuse
            if not await _edit(bot, rnd, text, kb):
                reuse = None
        if not reuse:
            rnd.message_id = (await bot.send_message(rnd.chat_id, text, reply_markup=kb)).message_id
        chat_id, new = rnd.chat_id, rnd.message_id
        await session.commit()
    if old and old != new:
        try:
            await bot.delete_message(chat_id, old)
        except TelegramAPIError:
            pass


async def _open(app: AppContext, chat_id: int, user: TgUser) -> tuple[int, bool]:
    """(round id, created). Call under the lock."""
    async with app.sessionmaker() as session:
        await _check_player(session, chat_id, user, app)
        rnd = await blackjack.active_round(session, chat_id)
        created = rnd is None
        if created:
            rnd = await blackjack.open_round(session, chat_id, user.id, datetime.now(UTC), app.config.games.blackjack)
        await session.commit()
        return rnd.id, created


async def open_table(bot: Bot, app: AppContext, chat_id: int, user: TgUser) -> None:
    """Open a table, or bring the current one to the bottom of the chat. Raises EconomyError."""
    async with _lock:
        round_id, _ = await _open(app, chat_id, user)
        await _show_table(bot, app, round_id)


@router.message(Command("blackjack", "bj"), group_only, flags={"throttle": 5})
async def blackjack_cmd(message: Message, app: AppContext) -> None:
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
            rnd = await blackjack.active_round(session, msg.chat.id)
        if rnd is not None and rnd.message_id == msg.message_id:  # a new round has just reused this message
            return "Тут уже йде новий раунд"
        try:
            await callback.bot.delete_message(msg.chat.id, msg.message_id)
        except TelegramAPIError as err:
            log.warning("Can't delete a blackjack result: %s", err)
            return "Не вдалося видалити повідомлення"
    return "Закрито"


def _move_answer(cards: str, action: str) -> str:
    points = blackjack.total(cards)
    if action == "stand":
        return f"✋ Зупиняєшся на {points}"
    text = f"{blackjack.card_label(cards[-2:])} → {points}"
    if points > 21:
        return f"💥 {text}. Перебір!"
    if points == 21:
        return f"🎯 {text}!"
    return f"✖️2 {text}. Чекаємо на дилера" if action == "double" else f"🃏 {text}. Ще чи досить?"


async def _act(app: AppContext, round_id: int, chat_id: int, user: TgUser, action: str, value: int) -> str:
    """Bets and moves; returns the answer for the player."""
    cfg, eco = app.config.games.blackjack, app.config.economy
    async with _lock, app.sessionmaker() as session:
        now = datetime.now(UTC)
        rnd = await session.get(BlackjackRound, round_id)
        if rnd is None or rnd.chat_id != chat_id or rnd.phase == blackjack.DONE:
            raise EconomyError("Цей раунд уже зіграно")
        if action == "bet":
            await _check_player(session, chat_id, user, app)
            answer = f"✅ Твоя ставка: {await blackjack.place_bet(session, rnd, user.id, value, now, cfg, eco)}"
        elif action == "back":
            bet = await blackjack.take_back(session, rnd, user.id, now, eco)
            answer = f"↩️ Повернуто {money(bet, eco)}" if bet else "Ти ще нічого не ставив(ла)"
        elif action == "deal":
            if rnd.phase != blackjack.BETTING:
                raise EconomyError("Карти вже роздано")
            if user.id != rnd.opener_id:
                raise EconomyError("Достроково роздає лише той, хто відкрив стіл")
            if not await blackjack.players(session, rnd.id):
                raise EconomyError("Спершу зробіть ставки")
            rnd.closes_at = now
            answer = "Роздаю карти!"
        else:
            key, tapped = (chat_id, user.id), time.monotonic()
            if tapped - _last_move.get(key, -TAP_PAUSE) < TAP_PAUSE:
                return "⏳ Не так швидко"
            hand = await blackjack.move(session, rnd, user.id, action, now, cfg, eco)
            _last_move[key] = tapped
            answer = _move_answer(hand.cards, action)
        await session.commit()
        _dirty.add(rnd.id)
    return answer


@router.callback_query(BlackjackCb.filter())
async def blackjack_button(callback: CallbackQuery, callback_data: BlackjackCb, app: AppContext) -> None:
    action, round_id, chat_id = callback_data.action, callback_data.round_id, callback.message.chat.id
    try:
        if action == "wait":
            answer = "Дилер відкриває карти"
        elif action == "new":
            answer = await _new_round(callback, app, round_id)
        elif action == "close":
            answer = await _close_result(callback, app)
        else:
            answer = await _act(app, round_id, chat_id, callback.from_user, action, callback_data.value)
    except EconomyError as err:
        await callback.answer(alert_text(err), show_alert=True)
        return
    await callback.answer(answer)


# ------------------------------------------------------------------ job


async def blackjack_tick(app: AppContext) -> None:
    """Every couple of seconds: deal, finish the rounds whose time is up, redraw the tables that changed."""
    global _started
    async with _lock, app.sessionmaker() as session:
        if not _started:
            _dirty.update(await blackjack.give_time(session, datetime.now(UTC), app.config.games.blackjack))
            await session.commit()
            _started = True
        due = [r.id for r in await blackjack.due_rounds(session, datetime.now(UTC))]
    for round_id in due:
        await _advance(app, round_id)
    while _dirty:
        round_id = _dirty.pop()
        async with app.sessionmaker() as session:
            rnd = await session.get(BlackjackRound, round_id)
            if rnd is None or rnd.phase == blackjack.DONE:
                continue
            text = await _table_text(session, rnd, app)
        await _edit(app.bot, rnd, text, _table_keyboard(rnd, app))


async def _advance(app: AppContext, round_id: int) -> None:
    """Bets are closed: deal. Moves are over (or there is nothing to decide): the dealer plays."""
    async with _lock:
        async with app.sessionmaker() as session:
            rnd, now, change = await session.get(BlackjackRound, round_id), datetime.now(UTC), 0
            if rnd.phase == blackjack.DONE or as_utc(rnd.closes_at) > now:  # somebody was faster
                return
            if rnd.phase == blackjack.BETTING:
                table = await blackjack.deal(session, rnd, now, app.config.games.blackjack)
            else:
                table = await blackjack.players(session, rnd.id)
            if rnd.phase == blackjack.PLAYING and as_utc(rnd.closes_at) <= now:
                table, change = await blackjack.settle(session, rnd, app.config.economy)
            await session.commit()
        if rnd.phase == blackjack.PLAYING:
            # the talk has pushed the table up: players must see their cards
            nearby = rnd.message_id and await _is_nearby(app, rnd.chat_id, rnd.message_id)
            try:
                await _show_table(app.bot, app, round_id, reuse=rnd.message_id if nearby else None)
            except TelegramAPIError as err:  # /blackjack shows it again
                log.warning("Failed to show the dealt cards: %s", err)
            _dirty.discard(round_id)
            return
    if not table:
        text = "🃏 <b>Блекджек</b>\n\nНіхто не поставив — стіл закрито"
        await _edit(app.bot, rnd, text, _finished_keyboard(round_id))
        return
    # the money is settled already, the rest is only the show; don't hold up the job
    run_background(_show_result(app, rnd, table, change))


async def _show_result(app: AppContext, rnd: BlackjackRound, table: list[blackjack.Player], change: int) -> None:
    hands = "\n".join(f"👤 {_name(p)} ({p.hand.bet}): {_cards(p.hand.cards)}" for p in table)
    await _edit(
        app.bot,
        rnd,
        f"🃏 <b>Блекджек</b>\n\n🎩 Дилер відкриває карти… {blackjack.card_label(rnd.dealer[:2])} 🂠\n\n{hands}",
        _markup(rnd.id, [("🎩 Хід дилера…", "wait")]),
    )
    await asyncio.sleep(SUSPENSE)
    text, kb = _result_text(rnd, table, change, app), _finished_keyboard(rnd.id)
    if not await _edit(app.bot, rnd, text, kb):
        try:
            await app.bot.send_message(rnd.chat_id, text, reply_markup=kb)
        except TelegramAPIError as err:
            log.warning("Failed to announce a blackjack result: %s", err)
