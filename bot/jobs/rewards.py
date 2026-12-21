"""Daily payout for the most active members of each group."""

from __future__ import annotations

import html
import logging
from datetime import UTC, date, datetime, timedelta

from sqlalchemy import func, select

from bot.context import AppContext
from bot.db.models import DailyStat
from bot.db.state import get_state, set_state
from bot.services import community, games
from bot.services.community import money, plural
from bot.services.titles import restricted_ids
from bot.utils import mention

log = logging.getLogger(__name__)
MEDALS = ["🥇", "🥈", "🥉"]
AUTHORS_TTL = timedelta(days=30)


async def pay_daily_rewards(app: AppContext, day: date | None = None) -> None:
    """Pay yesterday's (or `day`'s) top members. Safe to run repeatedly: each day is paid once."""
    day = day or datetime.now(app.config.tz).date() - timedelta(days=1)
    eco = app.config.economy
    for chat_id in app.settings.chats:
        if chat_id >= 0:  # private chats have no activity contest
            continue
        key = f"rewards:{chat_id}:{day.isoformat()}"
        async with app.sessionmaker() as session:
            if await get_state(session, key):
                continue
            # restricted members are skipped; the next most active take their place
            excluded = await restricted_ids(session, chat_id)
            ranked = await community.top_messages(
                session, chat_id, day, len(eco.daily_rewards) + len(excluded), until=day
            )
            winners = [(u, n) for u, n in ranked if u.id not in excluded][: len(eco.daily_rewards)]
            total, active = (
                await session.execute(
                    select(func.coalesce(func.sum(DailyStat.messages), 0), func.count(DailyStat.user_id)).where(
                        DailyStat.chat_id == chat_id, DailyStat.day == day, DailyStat.messages > 0
                    )
                )
            ).one()
            lines = []
            for place, ((user, n), reward) in enumerate(zip(winners, eco.daily_rewards, strict=False)):
                await community.change_balance(
                    session, chat_id, user.id, reward, f"daily_top_{place + 1}", start_balance=eco.start_balance
                )
                medal = MEDALS[place] if place < 3 else f"{place + 1}."
                lines.append(f"{medal} {html.escape(user.display_name)} — {n} · <b>+{money(reward, eco)}</b>")
            await set_state(session, key, {"paid": [u.id for u, _ in winners]})
            await community.prune_message_authors(session, datetime.now(UTC) - AUTHORS_TTL)
            await session.commit()

        if not winners:
            log.info("No activity in %s on %s, nothing to pay", chat_id, day)
            continue
        text = (
            f"🏆 <b>Підсумки дня {day:%d.%m}</b>\n\n"
            + "\n".join(lines)
            + f"\n\n💬 Всього: {total} {plural(int(total), ('повідомлення', 'повідомлення', 'повідомлень'))}"
            f" від {active} учасн."
        )
        try:
            await app.bot.send_message(chat_id, text, disable_notification=True)
        except Exception as err:  # noqa: BLE001 - payout is done, the announcement is best effort
            log.warning("Failed to announce rewards in %s: %s", chat_id, err)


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
            f"Банк {money(st.pot, eco)} · {st.tickets} квит. від {st.players} гравц.\n\n"
            f"🎉 Виграє {mention(result.winner_id, name)} ({result.winner_tickets} квит.) — "
            f"<b>+{money(result.prize, eco)}</b>" + (f"\n🔥 Згоріло {result.burned}" if result.burned else "")
        )
        try:
            await app.bot.send_message(chat_id, text)
        except Exception as err:  # noqa: BLE001
            log.warning("Failed to announce lottery in %s: %s", chat_id, err)
