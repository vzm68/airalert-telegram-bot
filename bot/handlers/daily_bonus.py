"""/daily — daily bonus with a streak."""

from __future__ import annotations

from datetime import datetime, time, timedelta

from aiogram import F, Router
from aiogram.filters import Command
from aiogram.types import Message
from aiogram.types import User as TgUser

from bot.context import AppContext
from bot.services import community, daily_bonus
from bot.services.community import EconomyError, money, plural
from bot.services.titles import ensure_active
from bot.utils import human_duration

router = Router(name="daily_bonus")
group_only = F.chat.type.in_({"group", "supergroup"})


def days(n: int) -> str:
    return f"{n} {plural(n, ('день', 'дні', 'днів'))}"


async def daily_text(app: AppContext, chat_id: int, user: TgUser) -> str:
    cfg, eco = app.config.daily_bonus, app.config.economy
    now = datetime.now(app.config.tz)
    try:
        async with app.sessionmaker() as session:
            await community.touch_user(session, user)
            await ensure_active(session, chat_id, user.id, app.config.reputation)
            result = await daily_bonus.claim(session, chat_id, user.id, now.date(), cfg, eco)
            await session.commit()
    except daily_bonus.AlreadyClaimed as err:
        midnight = datetime.combine(now.date() + timedelta(days=1), time(0), app.config.tz)
        return (
            f"⏳ Сьогоднішній бонус уже забрано. Наступний — через {human_duration(midnight - now)}\n"
            f"🔥 Серія: {days(err.streak)}"
        )
    except EconomyError as err:
        return str(err)

    lines = [f"🎁 <b>Щоденний бонус: +{money(result.total, eco)}</b>\n", f"🎲 Базовий: +{result.base}"]
    if result.streak > 1:
        lines.append(f"🔥 Серія {days(result.streak)}: +{result.streak_bonus}")
    if result.milestone:
        lines.append(f"🏆 {days(result.streak)} поспіль: +{result.milestone}")
    lines.append(f"\n💰 Баланс: {money(result.member.balance, eco)}")
    nxt = result.streak + 1
    upcoming = daily_bonus.streak_bonus(nxt, cfg)
    hint = f"Завтра серія {days(nxt)}"
    if upcoming:
        hint += f" → +{upcoming} до бонусу"
    if milestone := cfg.milestones.get(nxt):
        hint += f" і 🏆 +{milestone}"
    lines.append(f"<i>{hint}. Пропустиш день — серія згорить</i>")
    return "\n".join(lines)


@router.message(Command("daily", "bonus"), group_only)
async def daily_cmd(message: Message, app: AppContext) -> None:
    await message.reply(await daily_text(app, message.chat.id, message.from_user))
