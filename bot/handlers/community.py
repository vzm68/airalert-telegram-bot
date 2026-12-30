"""Statistics, wallet and ratings commands (group chats only)."""

from __future__ import annotations

import html
import logging
from datetime import date, datetime

from aiogram import F, Router
from aiogram.exceptions import TelegramAPIError
from aiogram.filters import Command, CommandObject
from aiogram.filters.callback_data import CallbackData
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

from bot.context import AppContext
from bot.db.models import User
from bot.filters import IsAdmin
from bot.services import bank, community, daily_bonus, daily_titles, lending, wheel
from bot.services.community import EconomyError, currency_name, money, plural
from bot.services.titles import is_restricted, loan_limit, title_for
from bot.utils import tg_name

log = logging.getLogger(__name__)
router = Router(name="community")

MEDALS = ["🥇", "🥈", "🥉"]
PERIODS = {
    "день": "today", "сьогодні": "today", "today": "today", "d": "today",
    "тиждень": "week", "week": "week", "7": "week", "w": "week",
    "місяць": "month", "month": "month", "30": "month", "m": "month",
    "все": "all", "всі": "all", "all": "all",
    "слова": "words", "слів": "words", "words": "words", "поле": "words",
}  # fmt: skip
PERIOD_TITLE = {"today": "за сьогодні", "week": "за 7 днів", "month": "за 30 днів", "all": "за весь час"}


class HideCb(CallbackData, prefix="hide"):
    """Deletes an answer together with the command. Not named «close»: the cleanup takes that for a panel."""

    user_id: int  # who asked
    command_id: int


group_only = F.chat.type.in_({"group", "supergroup"})


GROUP_COMMANDS = (
    "stats", "me", "top", "chatstats", "balance", "bal", "pay", "rich", "rep", "give",
    "shop", "additem", "delitem", "purchases", "slot", "spin", "duel", "lottery", "ticket", "lotto",
    "random", "giveaway", "day", "bank", "loan", "borrow", "repay",
    "deposit", "withdraw", "say",
)  # fmt: skip


@router.message(Command(*GROUP_COMMANDS), ~group_only)
async def not_in_group(message: Message) -> None:
    await message.reply("👥 Ця команда працює в груповому чаті")


def name(user: User) -> str:
    return html.escape(user.display_name)


def today(app: AppContext) -> date:
    return datetime.now(app.config.tz).date()


def close_button(message: Message) -> InlineKeyboardMarkup:
    """Under an answer to `message`: whoever asked can remove both."""
    closing = HideCb(user_id=message.from_user.id, command_id=message.message_id)
    return InlineKeyboardMarkup(
        inline_keyboard=[[InlineKeyboardButton(text="✖️ Закрити", callback_data=closing.pack())]]
    )


def words_count(n: int) -> str:
    return f"{n} {plural(n, ('слово', 'слова', 'слів'))}"


def msgs(n: int) -> str:
    return f"{n} {plural(n, ('повідомлення', 'повідомлення', 'повідомлень'))}"


async def resolve_target(message: Message, command: CommandObject, app: AppContext) -> tuple[int, str] | None:
    """Target user from a reply or an @username argument -> (user_id, display name)."""
    reply = message.reply_to_message
    if reply and reply.from_user and not reply.from_user.is_bot and not reply.forum_topic_created:
        async with app.sessionmaker() as session:
            await community.touch_user(session, reply.from_user)
            await session.commit()
        return reply.from_user.id, html.escape(tg_name(reply.from_user))
    for arg in (command.args or "").split():
        if arg.startswith("@"):
            async with app.sessionmaker() as session:
                user = await community.find_user(session, arg)
            if user:
                return user.id, name(user)
    return None


# ------------------------------------------------------------------ stats


def member_debts(mine: list[tuple[User, int]], lent: list[tuple[User, int]]) -> list[str]:
    """Lines about loans between members, see lending.by_person."""
    lines = []
    for label, people in (("Борг учасникам", mine), ("Позичено іншим", lent)):
        if people:
            who = ", ".join(f"{name(u)} {n}" for u, n in people)
            lines.append(f"🤝 {label}: <b>{sum(n for _, n in people)}</b> ({who})")
    return lines


async def stats_text(app: AppContext, chat_id: int, user_id: int) -> str:
    async with app.sessionmaker() as session:
        st = await community.member_stats(session, chat_id, user_id, today(app))
        day_titles = await daily_titles.titles_of(session, chat_id, user_id, today(app))
        loan = await bank.active_loan(session, chat_id, user_id)
        savings = await bank.savings_of(session, chat_id, user_id)
        personal = await lending.by_person(session, chat_id, user_id)
        bonus = await daily_bonus.describe(session, st.member, today(app)) if st else ""
        guessers = [(u.id, n) for u, n in await wheel.top_guessers(session, chat_id)]
    if st is None:
        return "🤷 Про цього учасника ще немає статистики"
    eco = app.config.economy
    rank = f"#{st.rank_total} з {st.members_total}" if st.rank_total else "—"
    rank_today = f"#{st.rank_today}" if st.rank_today else "ще не писав(ла)"
    guessed = next((f"<b>{n}</b> (#{i})" for i, (uid, n) in enumerate(guessers, 1) if uid == user_id), "<b>0</b>")
    since = st.member.joined_at.strftime("%d.%m.%Y")
    return (
        f"📊 <b>{name(st.user)}</b>\n\n"
        f"💬 Повідомлення:\n"
        f"  сьогодні: <b>{st.messages.today}</b> ({rank_today})\n"
        f"  за 7 днів: <b>{st.messages.week}</b>\n"
        f"  за 30 днів: <b>{st.messages.month}</b>\n"
        f"  за весь час: <b>{st.messages.total}</b> ({rank})\n\n"
        f"🎡 Вгадано слів: {guessed}\n"
        f"💰 Баланс: <b>{money(st.member.balance, eco)}</b>\n"
        + (f"🏦 Борг банку: <b>{bank.split_debt(loan, app.config.bank)}</b>\n" if loan else "")
        + "".join(f"{line}\n" for line in member_debts(*personal))
        + (f"📥 На депозиті: <b>{savings.total}</b>\n" if savings and savings.total else "")
        + f"⭐️ Репутація: <b>{st.member.reputation:+d}</b> · 🏷 {title_label(st.member.reputation, app)}\n"
        + (f"{bonus}\n" if bonus else "")
        + (f"🎖 Сьогодні: {', '.join(html.escape(t) + ' дня' for t in day_titles)}\n" if day_titles else "")
        + f"<i>У статистиці з {since}</i>"
    )


@router.message(Command("stats", "me"), group_only)
async def stats_cmd(message: Message, command: CommandObject, app: AppContext) -> None:
    target = await resolve_target(message, command, app)
    user_id = target[0] if target else message.from_user.id
    await message.reply(await stats_text(app, message.chat.id, user_id), reply_markup=close_button(message))


async def chatstats_text(app: AppContext, chat_id: int) -> str:
    day = today(app)
    async with app.sessionmaker() as session:
        st = await community.chat_stats(session, chat_id, day)
        leaders = await community.top_messages(session, chat_id, day, 3)
    lines = [
        "📈 <b>Статистика чату</b>\n",
        f"💬 Сьогодні: <b>{st.messages.today}</b> від {st.active_today} учасн.",
        f"💬 За 7 днів: <b>{st.messages.week}</b> від {st.active_week} учасн.",
        f"💬 За 30 днів: <b>{st.messages.month}</b>",
        f"💬 За весь час: <b>{st.messages.total}</b>",
        f"👥 Учасників у статистиці: {st.members}",
    ]
    if leaders:
        lines.append("\n🏃 Лідери дня:")
        lines += [f"{MEDALS[i]} {name(u)} — {n}" for i, (u, n) in enumerate(leaders)]
    return "\n".join(lines)


@router.message(Command("chatstats"), group_only)
async def chatstats_cmd(message: Message, app: AppContext) -> None:
    await message.answer(await chatstats_text(app, message.chat.id), reply_markup=close_button(message))


async def top_text(app: AppContext, chat_id: int, user_id: int, period: str) -> str:
    day = today(app)
    week_start, month_start = community.period_starts(day)
    since = {"today": day, "week": week_start, "month": month_start, "all": None}[period]
    async with app.sessionmaker() as session:
        rows = await community.top_messages(session, chat_id, since, limit=30)
    if not rows:
        return f"🤐 {PERIOD_TITLE[period].capitalize()} ще ніхто нічого не написав"
    lines = [f"🏆 <b>Рейтинг активності {PERIOD_TITLE[period]}</b>\n"]
    for i, (user, n) in enumerate(rows):
        place = MEDALS[i] if i < 3 else f"{i + 1}."
        me = " 👈" if user.id == user_id else ""
        lines.append(f"{place} {name(user)} — {n}{me}")
    lines.append("\n<i>/top день · тиждень · місяць · все · слова</i>")
    return "\n".join(lines)


async def words_text(app: AppContext, chat_id: int, user_id: int) -> str:
    async with app.sessionmaker() as session:
        rows = await wheel.top_guessers(session, chat_id)
    if not rows:
        return "🎡 У «Полі чудес» ще ніхто не вгадав жодного слова"
    lines = ["🎡 <b>Поле чудес: хто скільки слів вгадав</b>\n"]
    for i, (user, n) in enumerate(rows[:30]):
        place = MEDALS[i] if i < 3 else f"{i + 1}."
        me = " 👈" if user.id == user_id else ""
        lines.append(f"{place} {name(user)} — {words_count(n)}{me}")
    return "\n".join(lines)


@router.message(Command("top"), group_only)
async def top_cmd(message: Message, command: CommandObject, app: AppContext) -> None:
    period = PERIODS.get((command.args or "все").split()[0].lower(), "all")
    if period == "words":
        text = await words_text(app, message.chat.id, message.from_user.id)
    else:
        text = await top_text(app, message.chat.id, message.from_user.id, period)
    await message.answer(text, reply_markup=close_button(message))


# ------------------------------------------------------------------ economy


@router.message(Command("balance", "bal"), group_only)
async def balance_cmd(message: Message, command: CommandObject, app: AppContext) -> None:
    target = await resolve_target(message, command, app)
    eco = app.config.economy
    async with app.sessionmaker() as session:
        if target is None:
            await community.touch_user(session, message.from_user)
        member = await community.ensure_member(
            session, message.chat.id, target[0] if target else message.from_user.id, eco.start_balance
        )
        loan = await bank.active_loan(session, message.chat.id, member.user_id)
        savings = await bank.savings_of(session, message.chat.id, member.user_id)
        personal = await lending.by_person(session, message.chat.id, member.user_id)
        bonus = await daily_bonus.describe(session, member, today(app))
        await session.commit()
    who = target[1] if target else "У тебе"
    await message.reply(
        f"💰 {who}: <b>{money(member.balance, eco)}</b>"
        + (f"\n🏦 Борг банку: {bank.split_debt(loan, app.config.bank)}" if loan else "")
        + "".join(f"\n{line}" for line in member_debts(*personal))
        + (f"\n📥 На депозиті: {savings.total}" if savings and savings.total else "")
        + (f"\n{bonus}" if bonus else ""),
        reply_markup=close_button(message),
    )


@router.callback_query(HideCb.filter())
async def hide_answer(callback: CallbackQuery, callback_data: HideCb) -> None:
    if callback.from_user.id != callback_data.user_id:
        await callback.answer("Закрити може той, хто питав")
        return
    await callback.answer()
    msg = callback.message
    try:
        await callback.bot.delete_messages(msg.chat.id, [callback_data.command_id, msg.message_id])
    except TelegramAPIError as err:
        log.warning("Can't delete an answer with its command: %s", err)


@router.message(Command("pay"), group_only)
async def pay_cmd(message: Message, command: CommandObject, app: AppContext) -> None:
    eco = app.config.economy
    usage = (
        f"💸 Переказ {currency_name(eco)}:\n"
        "• у відповідь на повідомлення: <code>/pay 5</code>\n"
        "• або: <code>/pay @username 5</code>"
    )
    amount = next((int(a) for a in (command.args or "").split() if a.lstrip("-").isdigit()), None)
    target = await resolve_target(message, command, app)
    if amount is None or target is None:
        await message.reply(usage)
        return
    try:
        async with app.sessionmaker() as session:
            await community.touch_user(session, message.from_user)
            sender, returned, left = await lending.pay(
                session, message.chat.id, message.from_user.id, target[0], amount, eco, app.config.reputation
            )
            await session.commit()
    except EconomyError as err:
        await message.reply(f"❌ {err}")
        return
    await message.reply(
        f"✅ {html.escape(tg_name(message.from_user))} → {target[1]}: <b>{money(amount, eco)}</b>\n"
        + (
            f"🤝 У рахунок боргу: {returned}, " + (f"лишилося {left}\n" if left else "борг закрито\n")
            if returned
            else ""
        )
        + f"Залишок: {money(sender.balance, eco)}"
    )


@router.message(Command("give"), group_only, IsAdmin())
async def give_cmd(message: Message, command: CommandObject, app: AppContext) -> None:
    """Admin: mint (or burn with a negative amount) kalets."""
    eco = app.config.economy
    amount = next((int(a) for a in (command.args or "").split() if a.lstrip("-").isdigit()), None)
    target = await resolve_target(message, command, app)
    if not amount or target is None:
        await message.reply("Використання: у відповідь <code>/give 10</code> або <code>/give @username -5</code>")
        return
    async with app.sessionmaker() as session:
        member = await community.change_balance(
            session, message.chat.id, target[0], amount, "admin_grant",
            start_balance=eco.start_balance, counterparty_id=message.from_user.id,
        )  # fmt: skip
        await session.commit()
    sign = "+" if amount > 0 else "−"
    await message.reply(f"🏦 {target[1]}: {sign}{money(abs(amount), eco)} → {money(member.balance, eco)}")


async def rich_text(app: AppContext, chat_id: int) -> str:
    eco = app.config.economy
    async with app.sessionmaker() as session:
        members = await bank.richest(session, chat_id, 20)
        debts = {x.user_id: x.debt for x in await bank.active_loans(session, chat_id)}
        personal = await lending.total_debts(session, chat_id)
    if not members:
        return "💰 Поки що гаманців немає"
    lines = [f"💰 <b>Найбагатші</b> ({currency_name(eco)})\n"]
    for i, (m, saved) in enumerate(members):
        place = MEDALS[i] if i < 3 else f"{i + 1}."
        parts = (("депозит", saved), ("борг банку", debts.get(m.user_id)), ("борг учасникам", personal.get(m.user_id)))
        notes = [f"{label} {n}" for label, n in parts if n]
        lines.append(f"{place} {name(m.user)} — {m.balance + saved}" + (f" ({', '.join(notes)})" if notes else ""))
    return "\n".join(lines)


@router.message(Command("rich"), group_only)
async def rich_cmd(message: Message, app: AppContext) -> None:
    await message.answer(await rich_text(app, message.chat.id), reply_markup=close_button(message))


async def rep_text(app: AppContext, chat_id: int) -> str:
    async with app.sessionmaker() as session:
        members = [m for m in await community.top_members(session, chat_id, "reputation", 20) if m.reputation]
    if not members:
        return "⭐️ Репутацію ще ніхто не заробив. Пишіть у чат і ставте 👍 / ❤️ / 🔥 на повідомлення інших!"
    lines = ["⭐️ <b>Репутація</b>\n"]
    for i, m in enumerate(members):
        place = MEDALS[i] if i < 3 else f"{i + 1}."
        lines.append(f"{place} {name(m.user)} — {m.reputation:+d} · {title_label(m.reputation, app)}")
    rep = app.config.reputation
    lines.append(
        f"\n<i>{' '.join(rep.positive[:5])} і т.д. = +1 · {' '.join(rep.negative[:3])} і т.д. = −1 · "
        "титули: /titles</i>"
    )
    return "\n".join(lines)


@router.message(Command("rep"), group_only)
async def rep_cmd(message: Message, app: AppContext) -> None:
    await message.answer(await rep_text(app, message.chat.id), reply_markup=close_button(message))


def title_label(reputation: int, app: AppContext) -> str:
    title = html.escape(title_for(reputation, app.config.reputation))
    return f"🚫 <b>{title}</b>" if is_restricted(reputation) else f"<b>{title}</b>"


async def titles_text(app: AppContext) -> str:
    cfg = app.config.reputation
    tiers = sorted(cfg.titles, key=lambda t: t.min)
    lines = ["🏷 <b>Титули за репутацією</b>\n", f"менше 0 — 🚫 <b>{html.escape(cfg.restricted_title)}</b>"]
    for tier, nxt in zip(tiers, [*tiers[1:], None], strict=True):
        span = (
            f"{tier.min}+"
            if nxt is None
            else (f"{tier.min}" if nxt.min - 1 == tier.min else f"{tier.min}–{nxt.min - 1}")
        )
        lines.append(f"{span} — <b>{html.escape(tier.title)}</b> · позика до {loan_limit(tier.min, cfg)}")
    lines.append(
        f"\n🚫 «{html.escape(cfg.restricted_title)}» не можуть грати, купувати, переказувати калети, "
        "брати участь у розіграшах, отримувати нагороди дня і ставити оцінки, доки репутація не стане ≥ 0"
    )
    return "\n".join(lines)


@router.message(Command("titles"))
async def titles_cmd(message: Message, app: AppContext) -> None:
    await message.answer(await titles_text(app), reply_markup=close_button(message))
