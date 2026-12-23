"""/random: giveaways with a "join" button and a random winner when time is up."""

from __future__ import annotations

import html
import logging
from datetime import UTC, datetime

from aiogram import F, Router
from aiogram.exceptions import TelegramAPIError, TelegramBadRequest
from aiogram.filters import Command, CommandObject
from aiogram.filters.callback_data import CallbackData
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

from bot.context import AppContext
from bot.db.models import Giveaway, GiveawayEntry, User
from bot.filters import AllowedCallback
from bot.services import community, giveaway
from bot.services.community import EconomyError, as_utc
from bot.services.giveaway import GiveawayError
from bot.services.titles import ensure_active, restricted_ids
from bot.utils import mention, tg_name

log = logging.getLogger(__name__)
router = Router(name="giveaway")
router.callback_query.filter(AllowedCallback())
group_only = F.chat.type.in_({"group", "supergroup"})
MAX_NAMES = 40


class GiveawayCb(CallbackData, prefix="gw"):
    action: str  # join | end | cancel
    gid: int


def keyboard(g: Giveaway, count: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text=f"🙋 Беру участь ({count})", callback_data=GiveawayCb(action="join", gid=g.id).pack()
                )
            ],
            [
                InlineKeyboardButton(text="🏁 Завершити", callback_data=GiveawayCb(action="end", gid=g.id).pack()),
                InlineKeyboardButton(text="✖️ Скасувати", callback_data=GiveawayCb(action="cancel", gid=g.id).pack()),
            ],
        ]
    )


def render(g: Giveaway, creator: str, users: list[User], app: AppContext, winners: list[User] | None = None) -> str:
    tz = app.config.tz
    ends = as_utc(g.ends_at).astimezone(tz)
    when = ends.strftime("%H:%M") if ends.date() == datetime.now(tz).date() else ends.strftime("%d.%m %H:%M")
    lines = [f"🎁 <b>Розіграш: {html.escape(g.title)}</b>", f"Організатор: {html.escape(creator)}"]
    if g.winners_count > 1:
        lines.append(f"Переможців: {g.winners_count}")
    lines.append(f"{'Завершено' if g.finished else 'Завершення'}: {when}")
    names = [html.escape(u.display_name) for u in users]
    shown = ", ".join(names[:MAX_NAMES]) + (f" і ще {len(names) - MAX_NAMES}" if len(names) > MAX_NAMES else "")
    lines.append(f"\n👥 Учасники ({len(users)}): {shown or '—'}")
    if winners is not None:
        lines.append(
            "\n🎉 "
            + ("Переможці: " if len(winners) > 1 else "Переможець: ")
            + ", ".join(f"<b>{html.escape(w.display_name)}</b>" for w in winners)
            if winners
            else "\n😶 Ніхто не взяв участь"
        )
    elif not g.finished:
        lines.append("\nНатискай кнопку, щоб узяти участь (повторне натискання — вийти)")
    return "\n".join(lines)


async def _creator_name(session, g: Giveaway) -> str:
    u = await session.get(User, g.creator_id)
    return u.display_name if u else str(g.creator_id)


@router.message(Command("random", "giveaway"), group_only)
async def random_cmd(message: Message, command: CommandObject, app: AppContext) -> None:
    cfg = app.config.giveaway
    try:
        minutes, winners, title = giveaway.parse_args(command.args, cfg.default_minutes, cfg.max_days)
    except GiveawayError as err:
        await message.reply(
            f"🎁 {err}.\n\n<code>/random Розіграш сюрстремінгу</code> — на {cfg.default_minutes} хв\n"
            "<code>/random 2h Пиво</code> — на 2 години (також 15m, 1d)\n"
            "<code>/random 1h x3 Кава</code> — 3 переможці"
        )
        return
    async with app.sessionmaker() as session:
        await community.touch_user(session, message.from_user)
        try:
            await ensure_active(session, message.chat.id, message.from_user.id, app.config.reputation)
        except EconomyError as err:
            await message.reply(str(err))
            return
        g = await giveaway.create(
            session, message.chat.id, message.from_user.id, title, minutes, winners, datetime.now(UTC)
        )
        sent = await message.answer(render(g, tg_name(message.from_user), [], app), reply_markup=keyboard(g, 0))
        g.message_id = sent.message_id
        await session.commit()


async def _refresh(callback: CallbackQuery, app: AppContext, gid: int) -> None:
    async with app.sessionmaker() as session:
        g = await session.get(Giveaway, gid)
        users = await giveaway.participants(session, gid)
        creator = await _creator_name(session, g)
    try:
        await callback.message.edit_text(render(g, creator, users, app), reply_markup=keyboard(g, len(users)))
    except TelegramBadRequest as err:  # "message is not modified" on fast double taps
        log.debug("giveaway refresh skipped: %s", err)


@router.callback_query(GiveawayCb.filter(F.action == "join"))
async def join_cb(callback: CallbackQuery, callback_data: GiveawayCb, app: AppContext) -> None:
    async with app.sessionmaker() as session:
        await community.touch_user(session, callback.from_user)
        already_in = await session.get(GiveawayEntry, (callback_data.gid, callback.from_user.id))
        if already_in is None:  # joining (leaving is always allowed)
            try:
                await ensure_active(session, callback.message.chat.id, callback.from_user.id, app.config.reputation)
            except EconomyError as err:
                await callback.answer(str(err)[:200], show_alert=True)
                return
        joined = await giveaway.toggle_entry(session, callback_data.gid, callback.from_user.id)
        await session.commit()
    if joined is None:
        await callback.answer("Розіграш уже завершено", show_alert=True)
        return
    await callback.answer("🍀 Ти в грі!" if joined else "Ти вийшов(ла) з розіграшу")
    await _refresh(callback, app, callback_data.gid)


@router.callback_query(GiveawayCb.filter(F.action.in_({"end", "cancel"})))
async def end_cb(callback: CallbackQuery, callback_data: GiveawayCb, app: AppContext) -> None:
    async with app.sessionmaker() as session:
        g = await session.get(Giveaway, callback_data.gid)
    if g is None or g.finished:
        await callback.answer("Розіграш уже завершено", show_alert=True)
        return
    if callback.from_user.id != g.creator_id and callback.from_user.id not in app.settings.admins:
        await callback.answer("Завершити може лише організатор або адмін", show_alert=True)
        return
    await callback.answer()
    if callback_data.action == "cancel":
        async with app.sessionmaker() as session:
            g = await session.get(Giveaway, callback_data.gid)
            await giveaway.cancel(session, g)
            await session.commit()
        await callback.message.edit_text(f"✖️ Розіграш «{html.escape(g.title)}» скасовано")
        return
    await finish_giveaway(app, callback_data.gid)


async def finish_giveaway(app: AppContext, gid: int) -> None:
    async with app.sessionmaker() as session:
        g = await session.get(Giveaway, gid)
        if g is None or g.finished:
            return
        users = await giveaway.participants(session, gid)
        # members who became restricted after joining can't win
        winners = await giveaway.finish(session, g, excluded=await restricted_ids(session, g.chat_id))
        creator = await _creator_name(session, g)
        await session.commit()
    bot = app.bot
    try:
        if g.message_id:
            await bot.edit_message_text(render(g, creator, users, app, winners), chat_id=g.chat_id,
                                        message_id=g.message_id)  # fmt: skip
        if winners:
            names = ", ".join(mention(w.id, w.display_name) for w in winners)
            await bot.send_message(
                g.chat_id,
                f"🎉 Вітаємо! {names} {'виграють' if len(winners) > 1 else 'виграє'} «{html.escape(g.title)}»"
                f"\n<i>Серед {len(users)} учасн.</i>",
                reply_to_message_id=g.message_id,
            )
        else:
            await bot.send_message(g.chat_id, f"😶 У розіграші «{html.escape(g.title)}» ніхто не взяв участь",
                                   reply_to_message_id=g.message_id)  # fmt: skip
    except TelegramAPIError as err:
        log.warning("Failed to announce giveaway %s: %s", gid, err)


async def finish_due_giveaways(app: AppContext) -> None:
    async with app.sessionmaker() as session:
        ids = [g.id for g in await giveaway.due(session, datetime.now(UTC))]
    for gid in ids:
        await finish_giveaway(app, gid)
