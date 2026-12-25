"""/borrow @user 30: ask another member for kalets; they agree or refuse with a button."""

from __future__ import annotations

import html

from aiogram import F, Router
from aiogram.filters import Command, CommandObject
from aiogram.filters.callback_data import CallbackData
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

from bot.context import AppContext
from bot.db.models import User
from bot.filters import AllowedCallback
from bot.handlers.community import name, resolve_target
from bot.handlers.games import alert_text, first_int
from bot.services import bank, community, lending
from bot.services.community import EconomyError, money
from bot.utils import mention, tg_name

router = Router(name="lending")
router.callback_query.filter(AllowedCallback())
group_only = F.chat.type.in_({"group", "supergroup"})


class LendCb(CallbackData, prefix="lend"):
    action: str  # yes | no
    loan: int


@router.message(Command("borrow"), group_only, flags={"throttle": 5})
async def borrow_cmd(message: Message, command: CommandObject, app: AppContext) -> None:
    eco, chat_id, user = app.config.economy, message.chat.id, message.from_user
    amount, target = first_int(command.args), await resolve_target(message, command, app)
    if target is None:  # the username may be typed without @
        async with app.sessionmaker() as session:
            for word in (command.args or "").split():
                if not word.isdigit() and (found := await community.find_user(session, word)):
                    target = found.id, name(found)
                    break
    if amount is None or target is None:
        await message.reply(
            "🤝 Позичити в учасника, без відсотків:\n"
            "• <code>/borrow @username 30</code>\n"
            "• або у відповідь на повідомлення: <code>/borrow 30</code>\n\n"
            "Позичити в банку: <code>/loan 30</code>"
        )
        return
    try:
        async with app.sessionmaker() as session:
            await community.touch_user(session, user)
            loan = await lending.ask(session, chat_id, user.id, target[0], amount, eco, app.config.reputation)
            to_bank = await bank.active_loan(session, chat_id, user.id)
            to_members = sum(x.debt for x in await lending.debts(session, chat_id, borrower=user.id))
            await session.commit()
    except EconomyError as err:
        await message.reply(f"❌ {html.escape(str(err))}")
        return
    has = [f"{who} {n}" for who, n in (("банку", to_bank and to_bank.debt), ("учасникам", to_members)) if n]
    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text=f"✅ Позичити {amount}", callback_data=LendCb(action="yes", loan=loan.id).pack()
                ),
                InlineKeyboardButton(text="❌ Відхилити", callback_data=LendCb(action="no", loan=loan.id).pack()),
            ]
        ]
    )
    await message.answer(
        f"🤝 {mention(target[0], html.unescape(target[1]))}, {html.escape(tg_name(user))} просить позичити "
        f"<b>{money(amount, eco)}</b> без відсотків"
        + (f"\n⚠️ Уже винен(на): {', '.join(has)}" if has else "")
        + "\n<i>Запит діє добу</i>",
        reply_markup=kb,
    )


@router.callback_query(LendCb.filter())
async def lend_button(callback: CallbackQuery, callback_data: LendCb, app: AppContext) -> None:
    eco, msg, uid = app.config.economy, callback.message, callback.from_user.id
    try:
        async with app.sessionmaker() as session:
            loan = await lending.pending(session, msg.chat.id, callback_data.loan)
            if uid != loan.lender_id and not (callback_data.action == "no" and uid == loan.borrower_id):
                raise EconomyError("Відповісти може лише той, у кого просять")
            borrower = name(await session.get(User, loan.borrower_id))
            lender = name(await session.get(User, loan.lender_id))
            amount = money(loan.amount, eco)
            if callback_data.action == "yes":
                giver, taker = await lending.agree(session, loan, eco, app.config.reputation)
                total = await lending.owed(session, msg.chat.id, loan.borrower_id, loan.lender_id)
                text = (
                    f"🤝 {lender} позичає {borrower} <b>{amount}</b>"
                    + (f", разом борг {total}" if total != loan.amount else "")
                    + f"\nБаланси: {lender} {giver.balance}, {borrower} {taker.balance}\n"
                    "Повернути: <code>/pay</code> у відповідь або з @username, можна частинами"
                )
            else:
                if uid == loan.borrower_id:
                    text = f"↩️ {borrower} більше не просить {amount}"
                else:
                    text = f"❌ {lender} не позичає {borrower} {amount}"
                await session.delete(loan)
            await session.commit()
    except EconomyError as err:
        await callback.answer(alert_text(err), show_alert=True)
        return
    await callback.answer()
    await msg.edit_text(text)
