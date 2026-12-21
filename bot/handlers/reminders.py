"""/remind, /reminders and the job that delivers due reminders."""

from __future__ import annotations

import html
import logging
from datetime import UTC, datetime, timedelta

from aiogram import Router
from aiogram.exceptions import TelegramAPIError
from aiogram.filters import Command, CommandObject
from aiogram.filters.callback_data import CallbackData
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

from bot.context import AppContext
from bot.db.models import Reminder, User
from bot.filters import AllowedCallback
from bot.services import community, reminders
from bot.services.reminders import ReminderError
from bot.utils import human_duration, mention

log = logging.getLogger(__name__)
router = Router(name="reminders")
router.callback_query.filter(AllowedCallback())

USAGE = (
    "⏰ <b>Нагадування</b>\n\n"
    "<code>/remind 30m зняти пральку</code>\n"
    "<code>/remind 1h30m подзвонити мамі</code>\n"
    "<code>/remind 18:00 @user забрати посилку</code>\n"
    "<code>/remind завтра 9:00 оплатити інтернет</code>\n"
    "<code>/remind 25.12 10:00 привітати з Різдвом</code>\n\n"
    "Одиниці: m/хв, h/год, d/д. У відповідь на повідомлення — нагадаю саме про нього.\n"
    "Список і скасування: /reminders"
)


class ReminderCb(CallbackData, prefix="rem"):
    rid: int


def cancel_kb(rid: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[[InlineKeyboardButton(text="❌ Скасувати", callback_data=ReminderCb(rid=rid).pack())]]
    )


@router.message(Command("remind", "нагадай"))
async def remind_cmd(message: Message, command: CommandObject, app: AppContext) -> None:
    tz, cfg = app.config.tz, app.config.reminders
    now = datetime.now(tz)
    reply = message.reply_to_message
    try:
        parsed = reminders.parse(command.args, now)
        reminders.validate(parsed.due, now, cfg)
        if not parsed.text and not reply:
            raise ReminderError("Напиши, про що нагадати")
        async with app.sessionmaker() as session:
            await community.touch_user(session, message.from_user)
            target = None
            if parsed.username:
                target = await community.find_user(session, parsed.username)
                if target is None:
                    raise ReminderError(f"Не знаю @{html.escape(parsed.username)} — нехай спершу щось напише в чат")
                if target.id == message.from_user.id:
                    target = None
            r = await reminders.create(
                session,
                chat_id=message.chat.id,
                user_id=message.from_user.id,
                target_id=target.id if target else None,
                text=parsed.text,
                due=parsed.due,
                # reply: remind about that message; otherwise reply to the /remind itself
                message_id=reply.message_id if reply else message.message_id,
                cfg=cfg,
            )
            await session.commit()
    except ReminderError as err:
        await message.reply(USAGE if str(err) == "empty" else f"❌ {err}")
        return
    who = f" для <b>{html.escape(target.display_name)}</b>" if target else ""
    what = html.escape(parsed.text) if parsed.text else "про це повідомлення"
    await message.reply(
        f"⏰ Нагадаю{who} {reminders.when(parsed.due, now)} (через {human_duration(parsed.due - now)}):\n{what}",
        reply_markup=cancel_kb(r.id),
    )


@router.message(Command("reminders"))
async def reminders_cmd(message: Message, app: AppContext) -> None:
    tz = app.config.tz
    now = datetime.now(tz)
    async with app.sessionmaker() as session:
        rows = await reminders.active_for(session, message.chat.id, message.from_user.id)
        names = {u.id: u.display_name for u in [await session.get(User, i) for i in
                 {r.user_id for r in rows} | {r.target_id for r in rows if r.target_id}] if u}  # fmt: skip
    if not rows:
        await message.reply("⏰ Активних нагадувань немає.\n\n" + USAGE)
        return
    lines, buttons = ["⏰ <b>Твої нагадування</b>\n"], []
    for i, r in enumerate(rows[:20], 1):
        due = reminders.local(r.due_at, tz)
        extra = ""
        if r.target_id and r.target_id != message.from_user.id:
            extra = f" → {html.escape(names.get(r.target_id, '?'))}"
        elif r.user_id != message.from_user.id:
            extra = f" (від {html.escape(names.get(r.user_id, '?'))})"
        lines.append(f"{i}. {reminders.when(due, now)}{extra}: {html.escape(r.text) or '<i>повідомлення</i>'}")
        if r.user_id == message.from_user.id:
            buttons.append(InlineKeyboardButton(text=f"❌ {i}", callback_data=ReminderCb(rid=r.id).pack()))
    kb = InlineKeyboardMarkup(inline_keyboard=[buttons[i : i + 5] for i in range(0, len(buttons), 5)])
    await message.reply("\n".join(lines), reply_markup=kb if buttons else None)


@router.callback_query(ReminderCb.filter())
async def cancel_cb(callback: CallbackQuery, callback_data: ReminderCb, app: AppContext) -> None:
    async with app.sessionmaker() as session:
        r = await session.get(Reminder, callback_data.rid)
        if r is None or r.sent:
            await callback.answer("Це нагадування вже неактивне")
            return
        if callback.from_user.id not in (r.user_id, *app.settings.admins):
            await callback.answer("Скасувати може тільки автор", show_alert=True)
            return
        await session.delete(r)
        await session.commit()
    await callback.answer("Скасовано")
    try:
        if callback.message.text and callback.message.text.startswith("⏰ Нагадаю"):
            await callback.message.edit_text(f"🚫 <s>{html.escape(callback.message.text)}</s>")
    except TelegramAPIError:
        pass


async def send_due_reminders(app: AppContext) -> None:
    now = datetime.now(UTC)
    async with app.sessionmaker() as session:
        rows = await reminders.due(session, now)
        if not rows:
            return
        for r in rows:
            r.sent = True  # mark first: a failing chat must not be retried every 15 seconds forever
        users = {u.id: u for u in [await session.get(User, i) for i in
                 {r.user_id for r in rows} | {r.target_id for r in rows if r.target_id}] if u}  # fmt: skip
        await session.commit()
    for r in rows:
        author = users.get(r.user_id)
        target = users.get(r.target_id or r.user_id)
        who = mention(target.id, target.display_name) if target else "?"
        text = f"⏰ {who}, нагадую"
        if r.target_id and author:
            text += f" (від {html.escape(author.display_name)})"
        text += f":\n{html.escape(r.text)}" if r.text else " про це повідомлення ☝️"
        late = now - reminders.local(r.due_at, UTC)
        if late > timedelta(minutes=2):
            text += f"\n<i>Із запізненням на {human_duration(late)} — бот був недоступний</i>"
        try:
            await app.bot.send_message(
                r.chat_id, text, reply_to_message_id=r.message_id, allow_sending_without_reply=True
            )
        except TelegramAPIError as err:
            log.warning("Failed to send reminder %s: %s", r.id, err)
