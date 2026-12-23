"""Nightly settlement of each group: kalets and rating for activity, lotteries."""

from __future__ import annotations

import html
import logging
from datetime import UTC, date, datetime, timedelta

from aiogram.exceptions import TelegramAPIError

from bot.config import ReputationConfig
from bot.context import AppContext
from bot.db.state import get_state, set_state
from bot.handlers.lottery import drop_panel
from bot.handlers.reactions import title_shown
from bot.services import bank, community, games
from bot.services.community import RatingChange, money, plural
from bot.services.titles import is_restricted, restricted_ids, title_for
from bot.utils import mention

log = logging.getLogger(__name__)
MEDALS = ["🥇", "🥈", "🥉"]
MAX_NAMES = 25
AUTHORS_TTL = timedelta(days=30)


async def _left_chat(app: AppContext, chat_id: int, user_ids: list[int]) -> set[int]:
    """Who is no longer in the group: they must not be punished for silence forever."""
    gone = set()
    for user_id in user_ids:
        try:
            member = await app.bot.get_chat_member(chat_id, user_id)
            if getattr(member, "status", None) in ("left", "kicked"):
                gone.add(user_id)
        except TelegramAPIError as err:
            log.warning("Can't check member %s of %s: %s", user_id, chat_id, err)
    return gone


def _title_changes(changes: list[RatingChange], cfg: ReputationConfig) -> list[str]:
    lines = []
    for c in changes:
        old, new = title_for(c.reputation - c.delta, cfg), title_for(c.reputation, cfg)
        if old != new:
            icon = "🚫" if is_restricted(c.reputation) else "⬆️" if c.delta > 0 else "⬇️"
            lines.append(f"{icon} {html.escape(c.user.display_name)}: {html.escape(old)} → <b>{html.escape(new)}</b>")
    return lines


def _merge(changes: list[RatingChange]) -> list[RatingChange]:
    """One change per member, so a title is announced once: from the first to the last."""
    merged: dict[int, RatingChange] = {}
    for c in changes:
        old = merged.get(c.user.id)
        merged[c.user.id] = RatingChange(c.user, old.delta + c.delta, c.reputation) if old else c
    return list(merged.values())


def _shorten(items: list[str]) -> list[str]:
    """Keep the summary below Telegram's message limit."""
    return items if len(items) <= MAX_NAMES else [*items[:MAX_NAMES], f"…і ще {len(items) - MAX_NAMES}"]


async def pay_daily_rewards(app: AppContext, day: date | None = None) -> None:
    """Settle yesterday (or `day`): kalets and rating for activity, a growing penalty for silence.

    Safe to run repeatedly: each day is settled once.
    """
    day = day or datetime.now(app.config.tz).date() - timedelta(days=1)
    eco, rep = app.config.economy, app.config.reputation
    for chat_id in app.settings.chats:
        if chat_id >= 0:  # private chats have no activity contest
            continue
        key = f"rewards:{chat_id}:{day.isoformat()}"
        async with app.sessionmaker() as session:
            if await get_state(session, key):
                continue
            silent_ids = [m.user_id for m in await community.silent_members(session, chat_id, day, app.config.tz)]
        gone = await _left_chat(app, chat_id, silent_ids) if rep.silence_step else set()

        async with app.sessionmaker() as session:
            ranked = await community.top_messages(session, chat_id, day, None, until=day)
            # restricted members get no place; the next most active take theirs
            excluded = await restricted_ids(session, chat_id)
            contenders = [(u, n) for u, n in ranked if u.id not in excluded]
            place_of = {u.id: i for i, (u, _) in enumerate(contenders)}

            top, changes, others, outcasts = [], [], 0, 0
            for user, n in ranked:
                place = place_of.get(user.id)
                in_top = place is not None and place < len(eco.daily_rewards)
                # restricted members get rating only
                kalets = 0 if place is None else eco.daily_rewards[place] if in_top else eco.active_reward
                if kalets:
                    reason = f"daily_top_{place + 1}" if in_top else "daily_active"
                    member = await community.change_balance(
                        session, chat_id, user.id, kalets, reason, start_balance=eco.start_balance
                    )
                else:
                    member = await community.ensure_member(session, chat_id, user.id, eco.start_balance)
                change = community.reward_activity(member, place, rep)
                changes.append(change)
                if in_top:
                    medal = MEDALS[place] if place < 3 else f"{place + 1}."
                    top.append(
                        f"{medal} {html.escape(user.display_name)} — {n} · "
                        f"<b>+{money(kalets, eco)}</b> · ⭐️ {change.delta:+d}"
                    )
                elif place is None:
                    outcasts += 1
                else:
                    others += 1

            silent = []
            if ranked and rep.silence_step:  # a day without any messages = the bot was off, nobody is to blame
                for member in await community.silent_members(session, chat_id, day, app.config.tz):
                    if member.user_id not in gone:
                        silent.append(community.punish_silence(member, rep))
            changes += silent
            # a day without messages is not the debtors' fault either
            overdue = (
                await bank.punish_overdue(session, chat_id, day, app.config.bank, eco, app.config.tz) if ranked else []
            )
            changes = _merge(changes + overdue)
            await set_state(session, key, {"paid": [u.id for u, _ in contenders[: len(eco.daily_rewards)]]})
            await community.prune_message_authors(session, datetime.now(UTC) - AUTHORS_TTL)
            await session.commit()

        if not ranked:
            log.info("No activity in %s on %s, nothing to pay", chat_id, day)
            continue
        total = sum(n for _, n in ranked)
        blocks = [f"🏆 <b>Підсумки дня {day:%d.%m}</b>"]
        if top:
            blocks.append("\n".join(top))
        wrote = []
        rating = [f"⭐️ +{rep.active_reward}"] if rep.active_reward else []
        kalets = [f"<b>+{money(eco.active_reward, eco)}</b>"] if eco.active_reward else []
        if others and (kalets or rating):
            wrote.append(f"✍️ Інші, хто писав ({others}): " + " · ".join(kalets + rating))
        if outcasts and rating:
            wrote.append(f"🚫 {html.escape(rep.restricted_title.capitalize())}, хто писав ({outcasts}): {rating[0]}")
        if wrote:
            blocks.append("\n".join(wrote))
        if silent:
            silent.sort(key=lambda c: c.delta)
            names = [f"{html.escape(c.user.display_name)} {c.delta:+d}" for c in silent]
            blocks.append("🤐 Мовчали: " + ", ".join(_shorten(names)))
        if overdue:
            names = [f"{html.escape(c.user.display_name)} ⭐️ {c.delta:+d}" for c in overdue]
            blocks.append("⏰ Прострочили борг банку: " + ", ".join(_shorten(names)))
        if titles := _title_changes(changes, rep):
            blocks.append("🏷 <b>Нові титули</b>\n" + "\n".join(_shorten(titles)))
        blocks.append(
            f"💬 Всього: {total} {plural(total, ('повідомлення', 'повідомлення', 'повідомлень'))}"
            f" від {len(ranked)} учасн."
        )
        try:
            await app.bot.send_message(chat_id, "\n\n".join(blocks), disable_notification=True)
        except Exception as err:  # noqa: BLE001 - payout is done, the announcement is best effort
            log.warning("Failed to announce rewards in %s: %s", chat_id, err)
            continue
        for c in changes:
            if title_for(c.reputation - c.delta, rep) != title_for(c.reputation, rep):
                title_shown(app, chat_id, c.user.id, c.reputation)


async def settle_banks(app: AppContext, day: date | None = None) -> None:
    """Support poor banks and pay interest on deposits, once per day (default: yesterday)."""
    day = day or datetime.now(app.config.tz).date() - timedelta(days=1)
    for chat_id in app.settings.chats:
        if chat_id >= 0:
            continue
        key = f"bank_day:{chat_id}:{day.isoformat()}"
        async with app.sessionmaker() as session:
            if await get_state(session, key):
                continue
            await bank.support(session, chat_id, day, app.config.bank)
            paid = await bank.pay_interest(session, chat_id, app.config.bank)
            await set_state(session, key, {"interest": paid})
            await session.commit()


async def draw_lotteries(app: AppContext, day: date | None = None) -> None:
    """Draw `day`'s lottery (default: yesterday) in every group. Each day is drawn once."""
    day = day or datetime.now(app.config.tz).date() - timedelta(days=1)
    eco, cfg = app.config.economy, app.config.games.lottery
    for chat_id in app.settings.chats:
        if chat_id >= 0:
            continue
        key = f"lottery:{chat_id}:{day.isoformat()}"
        async with app.sessionmaker() as session:
            if await get_state(session, key):
                continue
            result = await games.draw_lottery(session, chat_id, day, cfg, eco)
            await set_state(session, key, {"winner": result.winner_id if result else None})
            winner = await session.get(community.User, result.winner_id) if result else None
            await session.commit()
        if result is None:
            continue
        st = result.state
        name = winner.display_name if winner else str(result.winner_id)
        text = (
            f"🎟 <b>Лотерея {day:%d.%m}</b>\n"
            f"Призовий фонд {money(st.pot, eco)} · {st.tickets} квит. від {st.players} гравц.\n\n"
            f"🎉 Виграє {mention(result.winner_id, name)} ({result.winner_tickets} квит.) — "
            f"<b>+{money(result.prize, eco)}</b>" + (f"\n🏦 У банк: {result.fee}" if result.fee else "")
        )
        if result.refunded:
            text = (
                f"🎟 <b>Лотерея {day:%d.%m}</b>\n"
                f"Грав лише {html.escape(name)}, тож розіграшу не було: {money(result.prize, eco)} повернуто"
            )
        await drop_panel(app, chat_id, day)
        try:
            await app.bot.send_message(chat_id, text)
        except Exception as err:  # noqa: BLE001
            log.warning("Failed to announce lottery in %s: %s", chat_id, err)
