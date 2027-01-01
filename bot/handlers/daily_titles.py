"""/day сніговик or "Хто сніговик дня?" -> random member gets the title until midnight. The holder can buy it off."""

from __future__ import annotations

import html
import logging
from datetime import datetime

from aiogram import F, Router
from aiogram.exceptions import TelegramAPIError
from aiogram.filters import Command, CommandObject
from aiogram.filters.callback_data import CallbackData
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message
from sqlalchemy.exc import IntegrityError

from bot.context import AppContext
from bot.db.models import DailyTitle
from bot.filters import AllowedCallback
from bot.handlers.community import close_button
from bot.handlers.games import alert_text
from bot.services import bank, community, daily_titles
from bot.services.community import EconomyError, money
from bot.services.games import take_bet
from bot.services.titles import ensure_active
from bot.utils import mention, tg_name

log = logging.getLogger(__name__)
router = Router(name="daily_titles")
router.callback_query.filter(AllowedCallback())
group_only = F.chat.type.in_({"group", "supergroup"})


class DropTitleCb(CallbackData, prefix="droptitle"):
    title_id: int


def _drop_keyboard(title: DailyTitle, app: AppContext) -> InlineKeyboardMarkup:
    text = f"🕊 Зняти з себе ({app.config.daily_titles.remove_price}💩)"
    button = InlineKeyboardButton(text=text, callback_data=DropTitleCb(title_id=title.id).pack())
    return InlineKeyboardMarkup(inline_keyboard=[[button]])


async def give_title(message: Message, raw_name: str, app: AppContext) -> None:
    cfg, eco = app.config.daily_titles, app.config.economy
    day = datetime.now(app.config.tz).date()
    user = message.from_user
    try:
        async with app.sessionmaker() as session:
            await community.touch_user(session, user)
            # a title that already exists today is just shown, so only new ones need an active member
            _name, key = daily_titles.normalize(raw_name, cfg)
            if await daily_titles.get_today(session, message.chat.id, day, key) is None:
                await ensure_active(session, message.chat.id, user.id, app.config.reputation)
            try:
                result = await daily_titles.assign(session, message.chat.id, day, raw_name, user.id, cfg)
                if result.created and cfg.price:  # without the money nothing is saved
                    await take_bet(session, message.chat.id, user.id, cfg.price, "day_title", eco)
                    await bank.deposit(session, message.chat.id, cfg.price)
                await session.commit()
            except IntegrityError:  # two people asked for the same title at the same moment
                await session.rollback()
                result = await daily_titles.assign(session, message.chat.id, day, raw_name, user.id, cfg)
    except EconomyError as err:
        await message.reply(f"❌ {err}")
        return

    title = html.escape(result.title.name)
    holder = result.user
    kb = _drop_keyboard(result.title, app)
    if result.title.removed:
        await message.reply(
            f"🕊 {html.escape(holder.display_name)} сьогодні вже відкупився(лась) від титулу «{title} дня». "
            "Новий розіграш титулу — завтра"
        )
    elif result.created:
        await message.answer(
            f"🎖 <b>{title.capitalize()} дня</b> — {mention(holder.id, holder.display_name)}!\n"
            "Титул діє до кінця доби 🕛" + (f" · коштувало {money(cfg.price, eco)}" if cfg.price else ""),
            reply_markup=kb,
        )
    else:
        await message.reply(
            f"🎖 {title.capitalize()} дня вже визначено: <b>{html.escape(holder.display_name)}</b>. "
            "Новий розіграш титулу — завтра",
            reply_markup=kb,
        )


@router.callback_query(DropTitleCb.filter())
async def drop_title(callback: CallbackQuery, callback_data: DropTitleCb, app: AppContext) -> None:
    """Only for the holder; restricted members can do it too."""
    msg, user, eco, price = (
        callback.message,
        callback.from_user,
        app.config.economy,
        app.config.daily_titles.remove_price,
    )
    chat_id = msg.chat.id
    try:
        async with app.sessionmaker() as session:
            await community.touch_user(session, user)
            # takes the write lock, so a double tap can't pay twice
            await community.ensure_member(session, chat_id, user.id, eco.start_balance)
            title = await session.get(DailyTitle, callback_data.title_id)
            if title is None or title.chat_id != chat_id or title.day != datetime.now(app.config.tz).date():
                raise EconomyError("Цей титул уже не діє")
            if title.user_id != user.id:
                raise EconomyError("Зняти титул може лише той, хто його носить")
            if title.removed:
                raise EconomyError("Титул уже знято")
            if price:
                await take_bet(session, chat_id, user.id, price, "day_title_drop", eco)
                await bank.deposit(session, chat_id, price)
            title.removed = True
            await session.commit()
    except EconomyError as err:
        await callback.answer(alert_text(err), show_alert=True)
        return
    await callback.answer("🕊 Титул знято")
    text = f"🕊 {mention(user.id, tg_name(user))} знімає з себе титул «{html.escape(title.name)} дня»" + (
        f" за {money(price, eco)}" if price else ""
    )
    try:
        await callback.bot.edit_message_text(text, chat_id=chat_id, message_id=msg.message_id)
    except TelegramAPIError as err:
        log.warning("Failed to show a dropped title: %s", err)


async def day_text(app: AppContext, chat_id: int) -> str:
    day = datetime.now(app.config.tz).date()
    async with app.sessionmaker() as session:
        rows = await daily_titles.today_titles(session, chat_id, day)
    if not rows:
        return (
            "🎖 Сьогодні титулів ще немає.\n"
            "Напиши <code>Хто сніговик дня?</code> або <code>/day сніговик</code> — і я оберу випадкового учасника"
        )
    lines = ["🎖 <b>Титули дня</b> (до 00:00)\n"]
    lines += [f"• {html.escape(t.name)} дня — <b>{html.escape(u.display_name)}</b>" for t, u in rows]
    return "\n".join(lines)


@router.message(Command("day"), group_only)
async def day_cmd(message: Message, command: CommandObject, app: AppContext) -> None:
    if command.args:
        await give_title(message, command.args, app)
        return
    await message.answer(await day_text(app, message.chat.id), reply_markup=close_button(message))


async def summarize_titles(app: AppContext) -> None:
    """In the evening: everybody with their titles of the day. Dropped ones are not named, nobody is notified."""
    day = datetime.now(app.config.tz).date()
    for chat_id in app.settings.chats:
        if chat_id >= 0:
            continue
        async with app.sessionmaker() as session:
            rows = await daily_titles.today_titles(session, chat_id, day)
        holders: dict[int, tuple[str, list[str]]] = {}
        for title, user in rows:
            holders.setdefault(user.id, (user.display_name, []))[1].append(title.name)
        if not holders:
            continue
        lines = [
            f"• <b>{html.escape(who)}</b>: {html.escape(', '.join(names))}"
            for who, names in sorted(holders.values(), key=lambda h: -len(h[1]))
        ]
        try:
            await app.bot.send_message(
                chat_id, "🎖 <b>Титули цього дня</b>\n\n" + "\n".join(lines), disable_notification=True
            )
        except TelegramAPIError as err:
            log.warning("Failed to post the titles of the day in %s: %s", chat_id, err)


@router.message(group_only, F.text.regexp(daily_titles.QUESTION_RE).as_("match"))
async def question_trigger(message: Message, match, app: AppContext) -> None:
    await give_title(message, match.group("name"), app)
