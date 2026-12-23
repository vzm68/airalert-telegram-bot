"""Bursts of GIFs and tiny messages: they would win the daily activity contest without any talking."""

from __future__ import annotations

from collections import defaultdict, deque
from datetime import datetime, timedelta

from aiogram.types import Message

from bot.config import AntispamConfig


def is_light(message: Message, cfg: AntispamConfig) -> bool:
    """A GIF, or a text of very few different letters: "ок", "+1", "ааааа", "ахаха"."""
    if message.animation:
        return True
    return message.text is not None and len({c for c in message.text.lower() if c.isalnum()}) <= cfg.short_letters


class SpamGuard:
    """Kept in memory: a restart forgives everybody."""

    def __init__(self) -> None:
        self._recent: dict[tuple[int, int], deque[datetime]] = defaultdict(deque)
        self._ignored_until: dict[tuple[int, int], datetime] = {}

    def check(self, message: Message, cfg: AntispamConfig) -> tuple[bool, bool]:
        """For a message that would be counted: (count it?, warn the author now?)."""
        if not cfg.max_light:
            return True, False
        key, now = (message.chat.id, message.from_user.id), message.date
        recent = self._recent[key]
        if is_light(message, cfg):
            recent.append(now)
        while recent and now - recent[0] >= timedelta(seconds=cfg.window_seconds):
            recent.popleft()
        until = self._ignored_until.get(key)
        if until and now < until:
            return False, False
        if len(recent) > cfg.max_light:
            self._ignored_until[key] = now + timedelta(minutes=cfg.ignore_minutes)
            return False, True
        return True, False
