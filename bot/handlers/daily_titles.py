"""/day сніговик or "Хто сніговик дня?" -> random member gets the title until midnight."""

from __future__ import annotations

import html
from datetime import datetime

from aiogram import F, Router
from aiogram.filters import Command, CommandObject
from aiogram.types import Message
from sqlalchemy.exc import IntegrityError

from bot.context import AppContext
from bot.services import community, daily_titles
from bot.services.community import EconomyError
from bot.services.titles import ensure_active
from bot.utils import mention

router = Router(name="daily_titles")
group_only = F.chat.type.in_({"group", "supergroup"})


async def give_title(message: Message, raw_name: str, app: AppContext) -> None:
    cfg = app.config.daily_titles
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
                await session.commit()
            except IntegrityError:  # two people asked for the same title at the same moment
                await session.rollback()
                result = await daily_titles.assign(session, message.chat.id, day, raw_name, user.id, cfg)
    except EconomyError as err:
        await message.reply(f"❌ {err}")
        return

    title = html.escape(result.title.name)
    holder = result.user
    if result.created:
        await message.answer(
            f"🎖 <b>{title.capitalize()} дня</b> — {mention(holder.id, holder.display_name)}!\n"
            "Титул діє до кінця доби 🕛"
        )
    else:
        await message.reply(
            f"🎖 {title.capitalize()} дня вже визначено: <b>{html.escape(holder.display_name)}</b>. "
            "Новий розіграш титулу — завтра"
        )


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
    await message.answer(await day_text(app, message.chat.id))


@router.message(group_only, F.text.regexp(daily_titles.QUESTION_RE).as_("match"))
async def question_trigger(message: Message, match, app: AppContext) -> None:
    await give_title(message, match.group("name"), app)
