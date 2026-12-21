"""Tiny helpers around the `state` key/value table."""

from __future__ import annotations

from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from bot.db.models import State


async def get_state(session: AsyncSession, key: str, default: Any = None) -> Any:
    row = await session.get(State, key)
    return default if row is None else row.value


async def set_state(session: AsyncSession, key: str, value: Any) -> None:
    row = await session.get(State, key)
    if row is None:
        session.add(State(key=key, value=value))
    else:
        row.value = value
