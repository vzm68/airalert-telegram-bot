from __future__ import annotations

import html
from datetime import timedelta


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


def mention(user_id: int, name: str) -> str:
    """Clickable name that notifies the user (use sparingly: winners, challenges)."""
    return f'<a href="tg://user?id={user_id}">{html.escape(name)}</a>'
