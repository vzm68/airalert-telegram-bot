"""Titles of the day: "хто сніговик дня?" -> a random active member holds it until midnight."""

from __future__ import annotations

import re
import secrets
from dataclasses import dataclass
from datetime import date, timedelta

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from bot.config import DailyTitlesConfig
from bot.db.models import DailyStat, DailyTitle, Member, User
from bot.services.community import EconomyError

# "Хто сніговик дня?", "хто тут сніговик дня", "Хто сьогодні сніговик дня ?"
QUESTION_RE = re.compile(
    r"^\s*[хк]то\s+(?:(?:тут|здесь|сьогодні|сегодня)\s+)?(?P<name>.+?)\s+дня\s*[?!.]*\s*$", re.IGNORECASE
)
CLEAN_RE = re.compile(r"\s+")


def normalize(raw: str, cfg: DailyTitlesConfig) -> tuple[str, str]:
    """User text -> (display name, key). Trailing "дня" is dropped: "сніговик дня" -> "сніговик"."""
    name = CLEAN_RE.sub(" ", raw).strip(" ?!.,\"'«»")
    name = re.sub(r"(^|\s+)дня$", "", name, flags=re.IGNORECASE).strip()
    if not name:
        raise EconomyError("Вкажи титул, наприклад <code>/day сніговик</code>")
    if len(name) > cfg.max_length:
        raise EconomyError(f"Задовгий титул (максимум {cfg.max_length} символів)")
    return name, name.casefold()


@dataclass(slots=True)
class Assignment:
    title: DailyTitle
    user: User
    created: bool  # False = the title was already given today


async def get_today(session: AsyncSession, chat_id: int, day: date, key: str) -> DailyTitle | None:
    return await session.scalar(
        select(DailyTitle).where(DailyTitle.chat_id == chat_id, DailyTitle.day == day, DailyTitle.key == key)
    )


async def candidates(session: AsyncSession, chat_id: int, day: date, cfg: DailyTitlesConfig) -> list[int]:
    """Members who wrote in the last N days and are not restricted (reputation >= 0)."""
    since = day - timedelta(days=cfg.candidate_days - 1)
    rows = await session.scalars(
        select(DailyStat.user_id)
        .join(Member, (Member.chat_id == DailyStat.chat_id) & (Member.user_id == DailyStat.user_id))
        .where(DailyStat.chat_id == chat_id, DailyStat.day >= since, DailyStat.messages > 0, Member.reputation >= 0)
        .distinct()
    )
    return sorted(rows.all())


async def assign(
    session: AsyncSession,
    chat_id: int,
    day: date,
    raw_name: str,
    created_by: int,
    cfg: DailyTitlesConfig,
    rng: secrets.SystemRandom | None = None,
) -> Assignment:
    name, key = normalize(raw_name, cfg)
    existing = await get_today(session, chat_id, day, key)
    if existing:
        return Assignment(existing, await session.get(User, existing.user_id), created=False)

    started = await session.scalar(
        select(func.count())
        .select_from(DailyTitle)
        .where(DailyTitle.chat_id == chat_id, DailyTitle.day == day, DailyTitle.created_by == created_by)
    )
    if (started or 0) >= cfg.max_per_user:
        raise EconomyError(f"Сьогодні ти вже роздав(ла) {cfg.max_per_user} титулів, решта — завтра")

    pool = await candidates(session, chat_id, day, cfg)
    if not pool:
        raise EconomyError("Немає з кого обирати: ніхто не писав останнім часом")
    user_id = (rng or secrets.SystemRandom()).choice(pool)
    title = DailyTitle(chat_id=chat_id, day=day, key=key, name=name, user_id=user_id, created_by=created_by)
    session.add(title)
    await session.flush()
    return Assignment(title, await session.get(User, user_id), created=True)


async def today_titles(session: AsyncSession, chat_id: int, day: date) -> list[tuple[DailyTitle, User]]:
    rows = await session.execute(
        select(DailyTitle, User)
        .join(User, User.id == DailyTitle.user_id)
        .where(DailyTitle.chat_id == chat_id, DailyTitle.day == day, DailyTitle.removed.is_(False))
        .order_by(DailyTitle.created_at)
    )
    return [(t, u) for t, u in rows.all()]


async def titles_of(session: AsyncSession, chat_id: int, user_id: int, day: date) -> list[str]:
    rows = await session.scalars(
        select(DailyTitle.name)
        .where(
            DailyTitle.chat_id == chat_id,
            DailyTitle.day == day,
            DailyTitle.user_id == user_id,
            DailyTitle.removed.is_(False),
        )
        .order_by(DailyTitle.created_at)
    )
    return list(rows.all())
