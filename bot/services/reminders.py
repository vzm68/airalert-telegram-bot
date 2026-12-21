"""/remind 30m зняти пральку · /remind 18:00 @user забрати посилку · /remind завтра 9:00 ...

Parsing works in local time; the DB stores UTC.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from bot.config import RemindersConfig
from bot.db.models import Reminder
from bot.services.community import as_utc

UNIT_MINUTES = {"m": 1, "min": 1, "хв": 1, "х": 1, "h": 60, "год": 60, "г": 60, "d": 1440, "д": 1440}
DURATION_RE = re.compile(r"^(?:\d{1,4}(?:min|m|хв|х|год|h|г|d|д))+$", re.IGNORECASE)
DURATION_PART_RE = re.compile(r"(\d{1,4})(min|m|хв|х|год|h|г|d|д)", re.IGNORECASE)
TIME_RE = re.compile(r"^([01]?\d|2[0-3])[:.]([0-5]\d)$")
DATE_RE = re.compile(r"^(0?[1-9]|[12]\d|3[01])\.(0?[1-9]|1[0-2])(?:\.(\d{2}|\d{4}))?$")
TOMORROW = {"завтра", "tomorrow"}
DAY_AFTER = {"післязавтра"}
DEFAULT_TIME = time(9, 0)


class ReminderError(Exception):
    pass


@dataclass(slots=True)
class Parsed:
    due: datetime  # local, aware
    username: str | None
    text: str


def _time(token: str) -> time | None:
    m = TIME_RE.match(token)
    return time(int(m.group(1)), int(m.group(2))) if m else None


def parse(args: str | None, now: datetime) -> Parsed:
    """`now` is local and aware. Returns local due time, optional @username and the text."""
    tokens = (args or "").split()
    if not tokens:
        raise ReminderError("empty")
    first = tokens[0].lower()
    due: datetime | None = None

    if DURATION_RE.match(first):
        minutes = sum(int(n) * UNIT_MINUTES[u.lower()] for n, u in DURATION_PART_RE.findall(first))
        due = now + timedelta(minutes=minutes)
        tokens.pop(0)
    elif first in TOMORROW or first in DAY_AFTER:
        tokens.pop(0)
        at = _time(tokens[0]) if tokens else None
        if at:
            tokens.pop(0)
        day = now.date() + timedelta(days=1 if first in TOMORROW else 2)
        due = datetime.combine(day, at or DEFAULT_TIME, now.tzinfo)
    elif m := DATE_RE.match(first):
        tokens.pop(0)
        at = _time(tokens[0]) if tokens else None
        if at:
            tokens.pop(0)
        year = int(m.group(3)) if m.group(3) else now.year
        year += 2000 if year < 100 else 0
        try:
            day = date(year, int(m.group(2)), int(m.group(1)))
        except ValueError as err:
            raise ReminderError("Такої дати не існує") from err
        due = datetime.combine(day, at or DEFAULT_TIME, now.tzinfo)
        if due <= now and not m.group(3):
            due = due.replace(year=year + 1)
    elif at := _time(first):
        tokens.pop(0)
        due = datetime.combine(now.date(), at, now.tzinfo)
        if due <= now:
            due += timedelta(days=1)
    else:
        raise ReminderError("Не зрозумів час. Приклади: 30m, 2h, 1h30m, 18:00, завтра 9:00, 25.12 10:00")

    username = None
    if tokens and tokens[0].startswith("@") and len(tokens[0]) > 1:
        username = tokens.pop(0)[1:]
    return Parsed(due, username, " ".join(tokens).strip())


def validate(due: datetime, now: datetime, cfg: RemindersConfig) -> None:
    if due <= now:
        raise ReminderError("Цей час уже минув")
    if due - now > timedelta(days=cfg.max_days):
        raise ReminderError(f"Не далі ніж на {cfg.max_days} днів уперед")


async def count_active(session: AsyncSession, user_id: int) -> int:
    return (
        await session.scalar(
            select(func.count()).select_from(Reminder).where(Reminder.user_id == user_id, Reminder.sent.is_(False))
        )
        or 0
    )


async def create(
    session: AsyncSession,
    *,
    chat_id: int,
    user_id: int,
    target_id: int | None,
    text: str,
    due: datetime,
    message_id: int | None,
    cfg: RemindersConfig,
) -> Reminder:
    if await count_active(session, user_id) >= cfg.max_active:
        raise ReminderError(f"У тебе вже {cfg.max_active} активних нагадувань. Видали зайві: /reminders")
    r = Reminder(chat_id=chat_id, user_id=user_id, target_id=target_id, text=text[:512],
                 due_at=due.astimezone(UTC), message_id=message_id)  # fmt: skip
    session.add(r)
    await session.flush()
    return r


async def active_for(session: AsyncSession, chat_id: int, user_id: int) -> list[Reminder]:
    """Reminders a member set, or that were set for them."""
    rows = await session.scalars(
        select(Reminder)
        .where(Reminder.chat_id == chat_id, Reminder.sent.is_(False))
        .where((Reminder.user_id == user_id) | (Reminder.target_id == user_id))
        .order_by(Reminder.due_at)
    )
    return list(rows.all())


async def due(session: AsyncSession, now: datetime) -> list[Reminder]:
    rows = await session.scalars(
        select(Reminder).where(Reminder.sent.is_(False), Reminder.due_at <= now.astimezone(UTC))
    )
    return list(rows.all())


def local(dt: datetime, tz: ZoneInfo) -> datetime:
    return as_utc(dt).astimezone(tz)


def when(due_local: datetime, now: datetime) -> str:
    """'о 18:00', 'завтра о 09:00', '25.12 о 10:00'."""
    t = due_local.strftime("%H:%M")
    if due_local.date() == now.date():
        return f"о {t}"
    if due_local.date() == now.date() + timedelta(days=1):
        return f"завтра о {t}"
    fmt = "%d.%m" if due_local.year == now.year else "%d.%m.%Y"
    return f"{due_local.strftime(fmt)} о {t}"
