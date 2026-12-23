from __future__ import annotations

import html
import unicodedata
from datetime import timedelta

from aiogram.types import User as TgUser


def human_duration(delta: timedelta) -> str:
    """`timedelta` -> "2 д. 3 год. 5 хв." (Ukrainian, compact)."""
    total_minutes = max(0, int(delta.total_seconds() // 60))
    days, rem = divmod(total_minutes, 60 * 24)
    hours, minutes = divmod(rem, 60)
    parts = []
    if days:
        parts.append(f"{days} д.")
    if hours:
        parts.append(f"{hours} год.")
    if minutes or not parts:
        parts.append(f"{minutes} хв.")
    return " ".join(parts)


def hhmm(minutes: int) -> str:
    """Minutes since midnight -> "HH:MM" (1440 -> "24:00")."""
    return f"{minutes // 60:02d}:{minutes % 60:02d}"


# letters and symbols by Unicode category, but drawn as nothing
_BLANK = set("\u115f\u1160\u2800\u3164\uffa0")


def visible_name(user_id: int, username: str | None, *parts: str | None) -> str:
    """The member's name; some set an invisible one, then the @username is shown."""
    name = " ".join(p for p in parts if p).strip()
    if any(unicodedata.category(c)[0] in "LNPS" and c not in _BLANK for c in name):
        return name
    return f"@{username}" if username else str(user_id)


def tg_name(user: TgUser) -> str:
    return visible_name(user.id, user.username, user.first_name, user.last_name)


def mention(user_id: int, name: str) -> str:
    """Clickable name that notifies the user (use sparingly: winners, challenges)."""
    return f'<a href="tg://user?id={user_id}">{html.escape(name)}</a>'
