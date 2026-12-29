"""/bank: the group's bank with buttons, /loan N, /repay, /deposit N, /withdraw and automatic debt collection."""

from __future__ import annotations

import html
import logging
import random
import time
from datetime import datetime

from aiogram import Bot, F, Router
from aiogram.exceptions import TelegramAPIError
from aiogram.filters import Command, CommandObject
from aiogram.filters.callback_data import CallbackData
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message
from aiogram.types import User as TgUser

from bot.context import AppContext
from bot.db.models import User
from bot.db.state import get_state, set_state
from bot.filters import AllowedCallback
from bot.handlers.games import alert_text, delete_quietly, first_int
from bot.services import bank, community, lending
from bot.services.community import EconomyError, money
from bot.services.titles import ensure_active, loan_limit
from bot.utils import mention

log = logging.getLogger(__name__)
router = Router(name="bank")
router.callback_query.filter(AllowedCallback())
group_only = F.chat.type.in_({"group", "supergroup"})

CONFIRM_SECONDS = 30
MAX_DEBTORS = 15  # and depositors
_asked: dict[tuple[int, int], tuple[int, float]] = {}  # (chat, user) -> (amount, when): a loan needs a second tap
_asked_repay: dict[tuple[int, int], tuple[int, float]] = {}  # the same for giving back a part of the debt


# a parody of microloan text messages; used in turn
REMINDERS = [
    "Шановний клієнте! Якщо ви повернете борг <b>зараз</b>, вам не доведеться платити зайвих відсотків 😉",
    "Вітаємо! 🎉 Вам СХВАЛЕНО повернення боргу! Без довідок, без поручителів, лише одна кнопка",
    "Ми цінуємо вас як клієнта. Але калети ми цінуємо трохи більше 💩",
    "Ваша кредитна історія сумує за вами 🥺 Порадуйте її: погасіть заборгованість сьогодні",
    "Тільки СЬОГОДНІ! Унікальна пропозиція: поверніть борг і отримайте абсолютно безкоштовно чисте сумління",
    "Вашу справу передано до відділу стягнення. Відділ стягнення — це я 🤖, і я нікуди не поспішаю",
    "Це автоматичне повідомлення. Якщо ви вже повернули борг, проігноруйте його. Але ж ви не повернули 🤨",
    "Ваші друзі вже знають про вашу заборгованість. Бо ми пишемо прямо в чат 📢",
]


class BankCb(CallbackData, prefix="bank"):
    action: str  # loan | repay | deposit | withdraw | mine | terms | panel | close
    amount: int = 0


# ------------------------------------------------------------------ panel


def button(text: str, action: str, amount: int = 0) -> InlineKeyboardButton:
    return InlineKeyboardButton(text=text, callback_data=BankCb(action=action, amount=amount).pack())


async def panel(app: AppContext, chat_id: int) -> tuple[str, InlineKeyboardMarkup]:
    cfg, eco = app.config.bank, app.config.economy
    async with app.sessionmaker() as session:
        available = await bank.balance(session, chat_id)
        loans = await bank.active_loans(session, chat_id)
        savings = await bank.all_savings(session, chat_id)
        queue = await bank.waiting(session, chat_id)
        shown = [*loans[:MAX_DEBTORS], *savings[:MAX_DEBTORS], *queue[:MAX_DEBTORS]]
        names = {x.user_id: (await session.get(User, x.user_id)).display_name for x in shown}
    owed = sum(x.amount for x in savings) + sum(x.pending for x in queue)
    blocks = [
        f"🏦 <b>Банк чату</b>\n\nУ касі: <b>{money(available, eco)}</b>"
        + (f"\nСума вкладів: <b>{owed}</b>" if owed else ""),
    ]
    if queue:
        lines = [f"{i}. {html.escape(names[x.user_id])} — {x.pending}" for i, x in enumerate(queue[:MAX_DEBTORS], 1)]
        if len(queue) > MAX_DEBTORS:
            lines.append(f"…і ще {len(queue) - MAX_DEBTORS}")
        blocks.append(
            "🆘 <b>Банк у скрутному становищі</b>\nЧерга на виплату, позик і скриньок поки немає:\n" + "\n".join(lines)
        )
    if savings:
        lines = [f"• {html.escape(names[x.user_id])} — {x.amount}" for x in savings[:MAX_DEBTORS]]
        if len(savings) > MAX_DEBTORS:
            lines.append(f"…і ще {len(savings) - MAX_DEBTORS}")
        blocks.append("💼 <b>Вкладники</b>\n" + "\n".join(lines))
    if loans:
        today, lines = datetime.now(app.config.tz).date(), []
        for x in loans[:MAX_DEBTORS]:
            due = bank.due_day(x, cfg, app.config.tz)
            when = f"⏰ прострочено з {due:%d.%m}" if today > due else f"до {due:%d.%m}"
            lines.append(f"• {html.escape(names[x.user_id])} — {bank.split_debt(x, cfg)}, {when}")
        if len(loans) > MAX_DEBTORS:
            lines.append(f"…і ще {len(loans) - MAX_DEBTORS}")
        blocks.append("📒 <b>Боржники банку</b>\n" + "\n".join(lines))
    amounts = [] if queue else [a for a in cfg.amounts if a <= bank.loanable(available, cfg)]
    if not amounts and not queue:
        blocks.append("Поки що позичати майже нічого: чекаємо, доки хтось програє 😏")

    rows = [[button(f"💸 {a}", "loan", a) for a in amounts]] if amounts else []
    rows.append([button(f"📥 {a}", "deposit", a) for a in cfg.amounts])
    rows.append([button("👤 Мій рахунок", "mine"), button("📤 Зняти депозит", "withdraw")])
    rows.append([button("✅ Повернути борг", "repay"), button("📜 Умови банку", "terms")])
    rows.append([button("✖️ Закрити", "close")])
    return "\n\n".join(blocks), InlineKeyboardMarkup(inline_keyboard=rows)


def terms(app: AppContext) -> tuple[str, InlineKeyboardMarkup]:
    """How the bank works, a page of the panel."""
    cfg = app.config.bank
    blocks = [
        "📜 <b>Умови банку</b>",
        "💰 У касу йде все, що програно в іграх, комісії та покупки в магазині. З неї платяться виграші",
        f"💸 <b>Позика</b> на {cfg.loan_days} дн. з комісією {cfg.interest:.0%}. Ліміт залежить від титулу (/titles), "
        f"у його межах можна добирати, строк рахується від першої позики. Борг забереться сам, "
        f"щойно на балансі вистачить на нього і ще {cfg.reserve:.0%} запасу. З боргом не можна робити перекази"
        + (f", за прострочення −{cfg.overdue_penalty} репутації щодня" if cfg.overdue_penalty else ""),
        f"✂️ Раз на день у випадковий час банк списує в рахунок боргу {cfg.levy:.0%} балансу, "
        f"а з прострочених {cfg.levy_overdue:.0%}",
        f"📥 <b>Депозит</b>: +{cfg.deposit_weekly:.0%} за тиждень. Вклади працюють у касі, тож якщо вона порожня, "
        "виплати доведеться почекати в черзі",
        "⌨️ Будь-яка сума: <code>/loan 30</code>, <code>/deposit 30</code>, <code>/withdraw 30</code>, "
        "борг частинами: <code>/repay 20</code>",
    ]
    rows = [[button("⬅️ Банк", "panel"), button("✖️ Закрити", "close")]]
    return "\n\n".join(blocks), InlineKeyboardMarkup(inline_keyboard=rows)


async def show_bank(bot: Bot, app: AppContext, chat_id: int) -> None:
    text, kb = await panel(app, chat_id)
    await bot.send_message(chat_id, text, reply_markup=kb)


@router.message(Command("bank"), group_only, flags={"throttle": 3})
async def bank_cmd(message: Message, app: AppContext) -> None:
    await show_bank(message.bot, app, message.chat.id)
    await delete_quietly(message)


# ------------------------------------------------------------------ loans


async def _borrow(app: AppContext, chat_id: int, user: TgUser, amount: int) -> str:
    cfg, eco = app.config.bank, app.config.economy
    async with app.sessionmaker() as session:
        await community.touch_user(session, user)
        await ensure_active(session, chat_id, user.id, app.config.reputation)
        loan, member = await bank.borrow(
            session, chat_id, user.id, amount, cfg, eco, app.config.reputation, app.config.tz
        )
        await session.commit()
    return (
        f"💸 Позика {money(amount, eco)} твоя, баланс {member.balance}. "
        f"Повернути {bank.split_debt(loan, cfg)} до {bank.due_day(loan, cfg, app.config.tz):%d.%m}, "
        f"борг забереться сам при балансі від {bank.collect_from(loan.amount, loan.debt, cfg)}"
    )


async def _repay(app: AppContext, chat_id: int, user: TgUser, amount: int | None = None) -> str:
    """`amount` None = the whole debt."""
    cfg, eco = app.config.bank, app.config.economy
    async with app.sessionmaker() as session:
        await community.touch_user(session, user)
        paid, loan, member = await bank.repay(session, chat_id, user.id, amount, eco)
        await session.commit()
    if not loan.debt:
        return f"✅ Повернуто {money(paid, eco)}, борг закрито: {bank.paid_off(loan, cfg)}. Баланс: {member.balance}"
    return (
        f"✅ Повернуто {money(paid, eco)}, лишилося {bank.split_debt(loan, cfg)} "
        f"до {bank.due_day(loan, cfg, app.config.tz):%d.%m}. Баланс: {member.balance}"
    )


@router.message(Command("loan"), group_only)
async def loan_cmd(message: Message, command: CommandObject, app: AppContext) -> None:
    amount = first_int(command.args)
    if amount is None:
        await message.reply("Формат: <code>/loan 30</code>. Скільки є в банку: /bank")
        return
    try:
        await message.reply(await _borrow(app, message.chat.id, message.from_user, amount))
    except EconomyError as err:
        await message.reply(f"❌ {err}")


@router.message(Command("repay"), group_only)
async def repay_cmd(message: Message, command: CommandObject, app: AppContext) -> None:
    amount = first_int(command.args)
    if command.args and amount is None:  # a typo must not take everything
        await message.reply("Формат: <code>/repay 20</code> частину боргу або весь: /repay")
        return
    try:
        await message.reply(await _repay(app, message.chat.id, message.from_user, amount))
    except EconomyError as err:
        await message.reply(f"❌ {err}")


# ------------------------------------------------------------------ deposits


async def _save(app: AppContext, chat_id: int, user: TgUser, amount: int) -> str:
    cfg, eco = app.config.bank, app.config.economy
    async with app.sessionmaker() as session:
        await community.touch_user(session, user)
        await ensure_active(session, chat_id, user.id, app.config.reputation)
        savings, member = await bank.save(session, chat_id, user.id, amount, cfg, eco)
        await session.commit()
    return f"📥 +{amount} на депозит, там {money(savings.amount, eco)}. Баланс: {member.balance}"


async def _withdraw(app: AppContext, chat_id: int, user: TgUser, amount: int | None) -> str:
    """Restricted members can do it too: these are their own kalets."""
    eco = app.config.economy
    async with app.sessionmaker() as session:
        await community.touch_user(session, user)
        asked, paid, savings, member = await bank.withdraw(session, chat_id, user.id, amount, eco)
        await session.commit()
    if paid < asked:
        return (
            f"🆘 Зараз банк у скрутному становищі. Видано {paid} з {asked}. "
            f"Решта ({savings.pending}) надійде, щойно в касі будуть кошти. Баланс: {member.balance}"
        )
    return f"📤 Знято {money(asked, eco)}, на депозиті {savings.amount}. Баланс: {member.balance}"


async def _my_account(app: AppContext, chat_id: int, user: TgUser) -> str:
    """Plain text for an alert, up to 200 characters."""
    cfg, eco = app.config.bank, app.config.economy
    async with app.sessionmaker() as session:
        await community.touch_user(session, user)
        member = await community.ensure_member(session, chat_id, user.id, eco.start_balance)
        loan = await bank.active_loan(session, chat_id, user.id)
        savings = await bank.savings_of(session, chat_id, user.id)
        mine = sum(x.debt for x in await lending.debts(session, chat_id, borrower=user.id))
        lent = sum(x.debt for x in await lending.debts(session, chat_id, lender=user.id))
        await session.commit()
    lines = [f"💰 Баланс: {member.balance}"]
    if savings:
        lines.append(f"📥 Депозит: {savings.amount} (зароблено {savings.earned})")
        if savings.pending:
            lines.append(f"⏳ У черзі на виплату: {savings.pending}")
    if loan:
        lines.append(f"🏦 Борг: {bank.split_debt(loan, cfg)} до {bank.due_day(loan, cfg, app.config.tz):%d.%m}")
    if mine:
        lines.append(f"🤝 Борг учасникам: {mine}")
    if lent:
        lines.append(f"🤝 Винні тобі: {lent}")
    lines.append(
        f"💸 Кредитний ліміт: {loan_limit(member.reputation, app.config.reputation)}, взято {bank.principal(loan, cfg)}"
    )
    return "\n".join(lines)


@router.message(Command("deposit"), group_only)
async def deposit_cmd(message: Message, command: CommandObject, app: AppContext) -> None:
    amount = first_int(command.args)
    if amount is None:
        await message.reply("Формат: <code>/deposit 30</code>, зняти: <code>/withdraw 30</code> або все: /withdraw")
        return
    try:
        await message.reply(await _save(app, message.chat.id, message.from_user, amount))
    except EconomyError as err:
        await message.reply(f"❌ {err}")


@router.message(Command("withdraw"), group_only)
async def withdraw_cmd(message: Message, command: CommandObject, app: AppContext) -> None:
    amount = first_int(command.args)
    if command.args and amount is None:  # a typo must not take everything
        await message.reply("Формат: <code>/withdraw 30</code> або все: /withdraw")
        return
    try:
        await message.reply(await _withdraw(app, message.chat.id, message.from_user, amount))
    except EconomyError as err:
        await message.reply(f"❌ {err}")


# ------------------------------------------------------------------ buttons


async def _loan_button(app: AppContext, chat_id: int, user: TgUser, amount: int) -> tuple[str, bool]:
    """(answer, done): the first tap only tells the price, so a stray one costs nothing."""
    cfg, eco, key, now = app.config.bank, app.config.economy, (chat_id, user.id), time.monotonic()
    asked, when = _asked.pop(key, (0, 0.0))
    if asked == amount and now - when < CONFIRM_SECONDS:
        return await _borrow(app, chat_id, user, amount), True
    async with app.sessionmaker() as session:
        await community.touch_user(session, user)
        await ensure_active(session, chat_id, user.id, app.config.reputation)
        loan = await bank.check_loan(session, chat_id, user.id, amount, cfg, eco, app.config.reputation, app.config.tz)
        await session.commit()
    _asked[key] = (amount, now)
    _, debt = bank.with_more(loan, amount, cfg)
    if loan:
        due = bank.due_day(loan, cfg, app.config.tz)
        return f"Добрати {amount}? Борг стане {debt}, строк той самий: до {due:%d.%m}. Натисни ще раз, щоб взяти", False
    return f"Позичити {amount}? Повернути доведеться {debt}. Натисни ще раз, щоб взяти", False


async def _repay_button(app: AppContext, chat_id: int, user: TgUser) -> tuple[str, bool]:
    """(answer, done): the whole debt at once; if there is not enough, everything there is after a second tap."""
    key, now = (chat_id, user.id), time.monotonic()
    async with app.sessionmaker() as session:
        await community.touch_user(session, user)
        member = await community.ensure_member(session, chat_id, user.id, app.config.economy.start_balance)
        loan = await bank.active_loan(session, chat_id, user.id)
        have = member.balance
        await session.commit()
    if loan is None or have >= loan.debt or have <= 0:
        return await _repay(app, chat_id, user), True
    asked, when = _asked_repay.pop(key, (0, 0.0))
    if asked == have and now - when < CONFIRM_SECONDS:
        return await _repay(app, chat_id, user, have), True
    _asked_repay[key] = (have, now)
    return f"Борг {loan.debt}, а в тебе {have}. Натисни ще раз, щоб віддати всі {have}. Менше: /repay 5", False


async def _edit(callback: CallbackQuery, text: str, kb: InlineKeyboardMarkup) -> None:
    msg = callback.message
    try:
        await callback.bot.edit_message_text(text, chat_id=msg.chat.id, message_id=msg.message_id, reply_markup=kb)
    except TelegramAPIError as err:
        log.warning("Failed to refresh the bank panel: %s", err)


@router.callback_query(BankCb.filter())
async def bank_button(callback: CallbackQuery, callback_data: BankCb, app: AppContext) -> None:
    msg, user = callback.message, callback.from_user
    if callback_data.action == "close":
        await callback.answer()
        try:
            await callback.bot.delete_message(msg.chat.id, msg.message_id)
        except TelegramAPIError as err:
            log.warning("Can't delete the bank panel: %s", err)
        return
    if callback_data.action in ("terms", "panel"):
        await callback.answer()
        await _edit(callback, *(terms(app) if callback_data.action == "terms" else await panel(app, msg.chat.id)))
        return
    try:
        if callback_data.action == "repay":
            answer, done = await _repay_button(app, msg.chat.id, user)
        elif callback_data.action == "deposit":
            answer, done = await _save(app, msg.chat.id, user, callback_data.amount), True
        elif callback_data.action == "withdraw":
            answer, done = await _withdraw(app, msg.chat.id, user, None), True
        elif callback_data.action == "mine":
            answer, done = await _my_account(app, msg.chat.id, user), False
        else:
            answer, done = await _loan_button(app, msg.chat.id, user, callback_data.amount)
    except EconomyError as err:
        await callback.answer(alert_text(err), show_alert=True)
        return
    await callback.answer(answer[:200], show_alert=True)
    if done:
        await _edit(callback, *await panel(app, msg.chat.id))


# ------------------------------------------------------------------ jobs


async def open_banks(app: AppContext) -> None:
    """Give every group's bank its starting capital, once."""
    for chat_id in app.settings.chats:
        if chat_id < 0:
            async with app.sessionmaker() as session:
                await bank.open_bank(session, chat_id, datetime.now(app.config.tz).date(), app.config.bank)
                await session.commit()


async def remind_debtors(app: AppContext, slot: int) -> None:
    """`slot` is the number of the reminder within the day. Without debtors it is silent."""
    cfg, today = app.config.bank, datetime.now(app.config.tz).date()
    pitch = REMINDERS[(today.toordinal() * len(cfg.remind_times) + slot) % len(REMINDERS)]
    kb = InlineKeyboardMarkup(
        inline_keyboard=[[InlineKeyboardButton(text="💳 Погасити борг", callback_data=BankCb(action="repay").pack())]]
    )
    for chat_id in app.settings.chats:
        async with app.sessionmaker() as session:
            loans = (await bank.active_loans(session, chat_id))[:MAX_DEBTORS]
            names = {x.user_id: (await session.get(User, x.user_id)).display_name for x in loans}
        if not loans:
            continue
        lines = []
        for x in loans:
            due = bank.due_day(x, cfg, app.config.tz)
            when = f"⏰ <b>прострочено</b> з {due:%d.%m}" if today > due else f"сплатити до {due:%d.%m}"
            lines.append(f"• {mention(x.user_id, names[x.user_id])} — <b>{bank.split_debt(x, cfg)}</b>, {when}")
        text = f"🏦 <b>КалетКредит</b>\n\n{pitch}\n\n" + "\n".join(lines)
        try:
            await app.bot.send_message(chat_id, text, reply_markup=kb)
        except TelegramAPIError as err:
            log.warning("Failed to remind debtors in %s: %s", chat_id, err)


def _levy_moment(now: datetime, app: AppContext) -> datetime | None:
    """A random moment in what is left of the day's window."""
    cfg = app.config.bank
    start = max(now, datetime.combine(now.date(), cfg.levy_from, now.tzinfo))
    end = datetime.combine(now.date(), cfg.levy_to, now.tzinfo)
    return start + (end - start) * random.random() if start < end else None


async def levy_tick(app: AppContext) -> None:
    """Once a day, when nobody expects it, take a part of every debt."""
    cfg, eco, now = app.config.bank, app.config.economy, datetime.now(app.config.tz)
    for chat_id in app.settings.chats:
        async with app.sessionmaker() as session:
            key = f"levy:{chat_id}"  # {"day": today, "at": the moment, None = nothing more today}
            state = await get_state(session, key) or {}
            if state.get("day") != now.date().isoformat():
                at = _levy_moment(now, app)
                await set_state(session, key, {"day": now.date().isoformat(), "at": at and at.isoformat()})
                await session.commit()
                continue
            if not state["at"] or datetime.fromisoformat(state["at"]) > now:
                continue
            taken = await bank.levy(session, chat_id, now.date(), cfg, eco, app.config.tz)
            await set_state(session, key, state | {"at": None})
            lines = [
                f"• {html.escape(member.user.display_name)} −{paid}, "
                + (f"лишилося {bank.split_debt(loan, cfg)}" if loan.debt else "борг закрито ✅")
                for paid, loan, member in taken
            ]
            await session.commit()
        if lines:
            try:
                await app.bot.send_message(
                    chat_id, "🏦 <b>Списано в рахунок боргу</b>\n" + "\n".join(lines), disable_notification=True
                )
            except TelegramAPIError as err:
                log.warning("Failed to announce a levy in %s: %s", chat_id, err)


async def collect_debts(app: AppContext) -> None:
    """Whoever has earned enough gives the loan back, and the bank pays those who wait for their savings."""
    cfg, eco = app.config.bank, app.config.economy
    for chat_id in app.settings.chats:
        async with app.sessionmaker() as session:
            lines = []
            for paid, loan, member in await bank.collect(session, chat_id, cfg, eco):
                name = html.escape(member.user.display_name)
                lines.append(
                    f"🏦 {name} повертає банку <b>{money(paid, eco)}</b> "
                    f"і закриває борг: {bank.paid_off(loan, cfg)}. Баланс: {member.balance}"
                )
            # parts are paid silently, otherwise every lost kalet would be a message
            for member in await bank.pay_queue(session, chat_id, eco):
                name = html.escape(member.user.display_name)
                lines.append(f"🏦 {name}: банк нарешті повернув увесь депозит. Баланс: {member.balance}")
            await session.commit()
        if lines:
            try:
                await app.bot.send_message(chat_id, "\n".join(lines), disable_notification=True)
            except TelegramAPIError as err:
                log.warning("Failed to announce collected debts in %s: %s", chat_id, err)
