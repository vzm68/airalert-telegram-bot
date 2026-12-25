from __future__ import annotations

from dataclasses import dataclass, field

import pytest

from bot.config import AppConfig
from bot.db import Base, create_engine_and_sessionmaker


@dataclass
class FakeNotifier:
    sent: list[str] = field(default_factory=list)
    failures: list[str] = field(default_factory=list)

    async def broadcast(self, text: str, **_):
        self.sent.append(text)

    async def admins_message(self, text: str, **_):
        self.sent.append(text)

    async def failure(self, component, error):
        self.failures.append(component)

    async def recovered(self, component):
        pass


@pytest.fixture
async def sessionmaker():
    engine, maker = create_engine_and_sessionmaker("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    yield maker
    await engine.dispose()


@pytest.fixture
def app_config() -> AppConfig:
    return AppConfig.model_validate(
        {
            "alerts": {"regions": [{"uid": 31, "name": "м. Київ"}]},
            "pinger": {"confirmations": 2},
            "daily_bonus": {"max": 0},  # balances in the tests stay predictable; it has its own tests
            "places": [{"id": "home", "name": "Дім", "ip": "192.0.2.1"}],
        }
    )
