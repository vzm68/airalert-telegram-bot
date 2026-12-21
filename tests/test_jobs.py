from types import SimpleNamespace

from sqlalchemy import select

from bot.db.models import AlertEvent, PowerEvent
from bot.jobs import alerts as alerts_job
from bot.jobs import pinger as pinger_job
from bot.services.alerts import AlertStatus
from bot.services.http import Http
from bot.services.outages import OutageService
from tests.conftest import FakeNotifier


class FakeAlerts:
    enabled = True

    def __init__(self, statuses):
        self.statuses = list(statuses)

    async def status(self, uid):
        return self.statuses.pop(0)


async def test_alert_start_and_end(sessionmaker, app_config):
    notifier = FakeNotifier()
    app = SimpleNamespace(
        config=app_config,
        sessionmaker=sessionmaker,
        notifier=notifier,
        alerts=FakeAlerts([AlertStatus.ACTIVE, AlertStatus.ACTIVE, AlertStatus.PARTIAL, AlertStatus.NONE]),
    )
    for _ in range(4):
        await alerts_job.check_alerts(app)
    assert len(notifier.sent) == 2
    assert "Повітряна тривога" in notifier.sent[0]
    assert "Відбій" in notifier.sent[1] and "Тривалість" in notifier.sent[1]
    async with sessionmaker() as s:
        events = (await s.scalars(select(AlertEvent))).all()
    assert len(events) == 1 and events[0].ended_at is not None


async def test_pinger_needs_confirmations(sessionmaker, app_config, monkeypatch):
    results = iter([True, False, True, False, False, True, True])

    async def fake_ping(_ip):
        return next(results)

    monkeypatch.setattr(pinger_job, "ping", fake_ping)
    notifier = FakeNotifier()
    app = SimpleNamespace(
        config=app_config,
        sessionmaker=sessionmaker,
        notifier=notifier,
        outages=OutageService(Http(), app_config.tz),
    )
    for _ in range(7):
        await pinger_job.check_power(app)
    # initial (silent), flap (ignored), off confirmed, on confirmed
    assert len(notifier.sent) == 2
    assert "зникла" in notifier.sent[0] and "мережа є" in notifier.sent[1]
    async with sessionmaker() as s:
        assert len((await s.scalars(select(PowerEvent))).all()) == 2
