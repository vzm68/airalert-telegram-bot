"""/exchange: bets on the price of a coin. One message with buttons per member; a placed bet stays in the chat."""

from __future__ import annotations

import asyncio
import html
import logging
from collections import defaultdict
from datetime import UTC, datetime, timedelta

from aiogram import Bot, F, Router
from aiogram.exceptions import TelegramAPIError
from aiogram.filters import Command
from aiogram.filters.callback_data import CallbackData
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message
from aiogram.types import User as TgUser

from bot.context import AppContext
from bot.db.models import MarketBet
from bot.filters import AllowedCallback
from bot.handlers.games import alert_text, delete_quietly, panel_name
from bot.handlers.roulette import _check_player
from bot.services import bank, community, market
from bot.services.community import EconomyError, as_utc, money
from bot.services.crypto import Ticker, price_text
from bot.services.http import HttpError
from bot.utils import mention

log = logging.getLogger(__name__)
router = Router(name="market")
router.callback_query.filter(AllowedCallback())
group_only = F.chat.type.in_({"group", "supergroup"})

GIVE_UP = timedelta(days=1)  # no price for so long: the stake goes back
MAX_LINES = 25
_used: set[tuple[int, int]] = set()  # panels that have become a bet: a double tap must not place another one


class MarketCb(CallbackData, prefix="mk"):
    action: str  # set | max | up | down | bets | new | close
    user_id: int
    symbol: str
    term: str
    stake: int


# ------------------------------------------------------------------ rendering


def _arrow(up: bool) -> str:
    return "📈 вище" if up else "📉 нижче"


def _until(bet: MarketBet, app: AppContext) -> str:
    end = as_utc(bet.expires_at).astimezone(app.config.tz)
    today = datetime.now(app.config.tz).date()
    return f"{end:%H:%M}" if end.date() == today else f"{end:%d.%m %H:%M}"


def _keyboard(cb: MarketCb, app: AppContext) -> InlineKeyboardMarkup:
    def button(text: str, **changes) -> InlineKeyboardButton:
        return InlineKeyboardButton(text=text, callback_data=cb.model_copy(update=changes).pack())

    def choice(text: str, chosen: bool, **changes) -> InlineKeyboardButton:
        return button(f"✅ {text}" if chosen else text, action="set", **changes)

    less, more = max(market.UNIT, cb.stake - market.UNIT), cb.stake + market.UNIT
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [choice(s, s == cb.symbol, symbol=s) for s in app.config.market.symbols],
            [choice(name, key == cb.term, term=key) for key, (_, name, _) in market.TERMS.items()],
            [button("➖ 10", action="set", stake=less), button("➕ 10", action="set", stake=more),
             button("Максимум", action="max")],
            [button("📈 Вище", action="up"), button("📉 Нижче", action="down")],
            [button("📂 Відкриті ставки", action="bets"), button("✖️ Закрити", action="close")],
        ]
    )  # fmt: skip


async def _tickers(app: AppContext) -> list[Ticker]:
    try:
        return await app.crypto.tickers(app.config.market.symbols)
    except HttpError as err:
        log.warning("No prices for the market: %s", err)
        raise EconomyError("Курси зараз недоступні, спробуй за хвилину") from err


async def _panel(
    app: AppContext, chat_id: int, user: TgUser, cb: MarketCb
) -> tuple[str, InlineKeyboardMarkup, MarketCb]:
    """The stake is cut to what the balance and the bank allow."""
    eco, cfg = app.config.economy, app.config.market
    tickers = await _tickers(app)
    async with app.sessionmaker() as session:
        await _check_player(session, chat_id, user, app)
        member = await community.ensure_member(session, chat_id, user.id, eco.start_balance)
        room = await market.room(session, chat_id, cfg)
        balance = member.balance
        await session.commit()
    most = min(balance // market.UNIT * market.UNIT, room)
    stake = max(market.UNIT, most if cb.action == "max" else min(cb.stake, most))
    cb = cb.model_copy(update={"stake": stake})
    if not room:
        limit = "⚠️ Банк зараз не може прийняти більше ставок"
    elif not most:
        limit = f"⚠️ Потрібно щонайменше {money(market.UNIT, eco)}"
    else:
        limit = f"Зараз можна поставити до {most}"
    text = (
        f"📊 <b>Біржа</b> · {html.escape(panel_name(user))}\n\n"
        + "\n".join(t.format() for t in tickers)
        + f"\n\nЧи буде <b>{cb.symbol}</b> вище, ніж зараз, {_when(cb.term)}?\n"
        f"Ставка: <b>{money(stake, eco)}</b> → виграш <b>{market.prize(stake, cfg)}</b>\n"
        f"💰 Баланс: {balance}. {limit}"
    )
    return text, _keyboard(cb, app), cb


def _when(term: str) -> str:
    return {"1h": "через годину", "1d": "через добу", "1w": "через тиждень"}[term]


async def _bets_text(app: AppContext, chat_id: int) -> str:
    async with app.sessionmaker() as session:
        rows = await market.open_bets(session, chat_id)
    if not rows:
        return "📂 Відкритих ставок немає"
    now = {t.symbol: t.price for t in await _tickers(app)}
    lines = []
    for bet, user in rows[:MAX_LINES]:
        price = now.get(bet.symbol)
        ahead = price is not None and price != bet.opened_price and (price > bet.opened_price) == bet.up
        lines.append(
            f"{'🟢' if ahead else '🔴'} {html.escape(user.display_name)}: {bet.stake} на {bet.symbol} "
            f"{_arrow(bet.up)} ${price_text(bet.opened_price)} до {_until(bet, app)}"
        )
    if len(rows) > MAX_LINES:
        lines.append(f"…і ще {len(rows) - MAX_LINES}")
    return "📂 <b>Відкриті ставки</b>\n🟢 зараз виграє · 🔴 програє\n\n" + "\n".join(lines)


# ------------------------------------------------------------------ opening


async def open_panel(bot: Bot, app: AppContext, chat_id: int, user: TgUser) -> None:
    """Raises EconomyError."""
    cfg = app.config.market
    if not cfg.enabled:
        raise EconomyError("Біржа зараз на доопрацюванні 🛠")
    cb = MarketCb(action="set", user_id=user.id, symbol=cfg.symbols[0], term="1h", stake=market.UNIT)
    text, keyboard, _ = await _panel(app, chat_id, user, cb)
    await bot.send_message(chat_id, text, reply_markup=keyboard)


@router.message(Command("exchange", "birzha"), group_only, flags={"throttle": 5})
async def market_cmd(message: Message, app: AppContext) -> None:
    try:
        await open_panel(message.bot, app, message.chat.id, message.from_user)
    except EconomyError as err:
        await message.reply(f"❌ {err}")
        return
    await delete_quietly(message)


# ------------------------------------------------------------------ buttons


async def _place(app: AppContext, callback: CallbackQuery, cb: MarketCb) -> None:
    """The panel turns into the bet."""
    msg, user, eco = callback.message, callback.from_user, app.config.economy
    key = (msg.chat.id, msg.message_id)
    if key in _used:
        raise EconomyError("Цю ставку вже прийнято")
    _used.add(key)
    try:
        try:
            price = await app.crypto.price(cb.symbol)  # not the cached one
        except HttpError as err:
            log.warning("No price for a bet: %s", err)
            raise EconomyError("Курс зараз недоступний, спробуй за хвилину") from err
        async with app.sessionmaker() as session:
            await _check_player(session, msg.chat.id, user, app)
            bet = await market.place(
                session, msg.chat.id, user.id, cb.symbol, cb.action == "up", cb.term, cb.stake, price,
                datetime.now(UTC), app.config.market, eco,
            )  # fmt: skip
            await session.commit()
    except BaseException:
        _used.discard(key)
        raise
    await callback.answer("✅ Ставку прийнято")
    again = cb.model_copy(update={"action": "new"})
    text = (
        f"📊 <b>{html.escape(panel_name(user))}</b>: {money(bet.stake, eco)} на те, що <b>{bet.symbol}</b> буде "
        f"<b>{_arrow(bet.up)}</b> ${price_text(bet.opened_price)}\n"
        f"⏳ До {_until(bet, app)} · виграш {bet.prize}"
    )
    keyboard = InlineKeyboardMarkup(
        inline_keyboard=[[InlineKeyboardButton(text="🔄 Ще ставка", callback_data=again.pack())]]
    )
    try:
        await msg.edit_text(text, reply_markup=keyboard)
    except TelegramAPIError as err:
        log.warning("Failed to show a market bet: %s", err)


@router.callback_query(MarketCb.filter())
async def market_button(callback: CallbackQuery, callback_data: MarketCb, app: AppContext) -> None:
    msg, user, cb = callback.message, callback.from_user, callback_data
    try:
        if cb.action == "new":  # under somebody's bet: anyone may open their own panel
            await open_panel(callback.bot, app, msg.chat.id, user)
            await callback.answer()
            return
        if user.id != cb.user_id:
            raise EconomyError("Це не твоя панель. Відкрий свою: /exchange")
        if cb.action == "close":
            await callback.answer()
            await delete_quietly(msg)
            return
        if cb.action in ("up", "down"):
            await _place(app, callback, cb)
            return
        if cb.action == "bets":
            text = await _bets_text(app, msg.chat.id)
            back = cb.model_copy(update={"action": "set"})
            close = cb.model_copy(update={"action": "close"})
            keyboard = InlineKeyboardMarkup(
                inline_keyboard=[
                    [InlineKeyboardButton(text="⬅️ Назад", callback_data=back.pack()),
                     InlineKeyboardButton(text="✖️ Закрити", callback_data=close.pack())]
                ]
            )  # fmt: skip
        else:
            text, keyboard, shown = await _panel(app, msg.chat.id, user, cb)
            if shown.stake < cb.stake:
                await callback.answer(f"Більше ніж {shown.stake} зараз не можна")
    except EconomyError as err:
        await callback.answer(alert_text(err), show_alert=True)
        return
    try:
        if (msg.chat.id, msg.message_id) not in _used:
            await msg.edit_text(text, reply_markup=keyboard)
        await callback.answer()
    except TelegramAPIError as err:
        if "not modified" not in str(err):
            log.warning("Failed to update a market panel: %s", err)


# ------------------------------------------------------------------ job


async def market_tick(app: AppContext) -> None:
    """Finish the bets whose time is up; those that end together are announced in one message."""
    now = datetime.now(UTC)
    async with app.sessionmaker() as session:
        bets = await market.due(session, now)
    prices: dict[int, dict[int, float | None]] = defaultdict(dict)
    known: dict[tuple[str, datetime], float | None] = {}
    for bet in bets:
        end = as_utc(bet.expires_at)
        moment = (bet.symbol, end)
        if moment not in known:
            try:
                known[moment] = await app.crypto.price_at(bet.symbol, end)
            except HttpError as err:
                log.warning("No final price of %s: %s", bet.symbol, err)
                known[moment] = None
        if known[moment] is not None or now - end > GIVE_UP:  # otherwise the next tick tries again
            prices[bet.chat_id][bet.id] = known[moment]
    for chat_id, final in prices.items():
        async with app.sessionmaker() as session:
            table, change = await market.settle(session, chat_id, final, app.config.economy)
            await session.commit()
        for i in range(0, len(table), MAX_LINES):
            last = i + MAX_LINES >= len(table)
            await _announce(app, chat_id, table[i : i + MAX_LINES], _bank_line(table, change) if last else "")
        await asyncio.sleep(0)


def _bank_line(table: list[market.Settled], change: int) -> str:
    return bank.game_line(sum(s.bet.won - s.bet.stake for s in table), change)


def _result_line(s: market.Settled) -> str:
    bet, who = s.bet, mention(s.user.id, s.user.display_name)
    if bet.closed_price is None:
        return f"🛠 {who}: курс {bet.symbol} невідомий, ставку {bet.stake} повернуто"
    move = (
        f"{bet.symbol} {market.TERMS[bet.term][2]}: ${price_text(bet.opened_price)} → ${price_text(bet.closed_price)}"
    )
    if bet.won == bet.stake:
        return f"↩️ {who}: ставку {bet.stake} повернуто, курс не змінився\n{move}"
    icon, result = ("🎉", f"+{bet.won - bet.stake}") if bet.won else ("💸", f"−{bet.stake}")
    return f"{icon} {who}: <b>{result}</b> ({_arrow(bet.up)})\n{move}"


async def _announce(app: AppContext, chat_id: int, table: list[market.Settled], footer: str) -> None:
    blocks = ["📊 <b>Біржа: підсумок</b>", *(_result_line(s) for s in table), *([footer] if footer else [])]
    try:
        await app.bot.send_message(chat_id, "\n\n".join(blocks))
    except TelegramAPIError as err:
        log.warning("Failed to announce market results in %s: %s", chat_id, err)
