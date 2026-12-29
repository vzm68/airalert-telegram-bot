from types import SimpleNamespace

import pytest
from sqlalchemy import select

from bot.db.models import AlertEvent, PowerEvent
from bot.jobs import alerts as alerts_job
from bot.jobs import pinger as pinger_job
from bot.services.alerts import AlertsClient, AlertStatus
from bot.services.http import Http, HttpError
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
        alerts=FakeAlerts([AlertStatus.RED, AlertStatus.RED, AlertStatus.PARTIAL, AlertStatus.NONE]),
    )
    for _ in range(4):
        await alerts_job.check_alerts(app)
    assert len(notifier.sent) == 2
    assert "Повітряна тривога" in notifier.sent[0]
    assert "Відбій" in notifier.sent[1] and "Тривалість" in notifier.sent[1]
    async with sessionmaker() as s:
        events = (await s.scalars(select(AlertEvent))).all()
    assert len(events) == 1 and events[0].ended_at is not None


async def test_alert_levels(sessionmaker, app_config):
    from bot.db.state import get_state, set_state
    from bot.handlers.home import alerts_text

    red, yellow, partial, none = AlertStatus.RED, AlertStatus.YELLOW, AlertStatus.PARTIAL, AlertStatus.NONE
    notifier = FakeNotifier()
    app = SimpleNamespace(config=app_config, sessionmaker=sessionmaker, notifier=notifier, alerts=None)

    async def after(*statuses):
        """Messages sent after these statuses."""
        count = len(notifier.sent)
        app.alerts = FakeAlerts(statuses)
        for _ in statuses:
            await alerts_job.check_alerts(app)
        return notifier.sent[count:]

    assert await after(none, partial) == []
    [text] = await after(yellow, yellow)
    assert "Повітряна тривога! Жовтий рівень" in text and "м. Київ" in text
    assert "🟡 тривога, жовтий рівень" in await alerts_text(app)
    [text] = await after(partial, yellow, red, red)
    assert "підвищено до червоного" in text
    assert "🔴 тривога, червоний рівень" in await alerts_text(app)
    [text] = await after(yellow)
    assert "знижено до жовтого" in text and "триває" in text
    [text] = await after(none)
    assert "Відбій" in text and "🟢 тихо" in await alerts_text(app)
    async with sessionmaker() as s:
        assert len((await s.scalars(select(AlertEvent))).all()) == 1  # one alert, whatever its levels were

    # an alert that was active during the update has no level yet: it is only remembered
    async with sessionmaker() as s:
        await set_state(s, alerts_job.state_key(31), {"active": True, "event_id": 1})
        await s.commit()
    assert await after(yellow) == []
    async with sessionmaker() as s:
        assert (await get_state(s, alerts_job.state_key(31)))["level"] == "yellow"
    assert len(await after(red)) == 1


async def test_alert_codes():
    class FakeHttp:
        async def get_json(self, url, params):
            assert "/v2/" in url
            return self.code

    client = AlertsClient(FakeHttp(), "t")
    for code, status in (("R", "RED"), ("Y", "YELLOW"), ("P", "PARTIAL"), ("N", "NONE"), ("A", "RED")):
        client.http.code = code
        assert await client.status(31) == AlertStatus[status]
    client.http.code = "?"
    with pytest.raises(HttpError):
        await client.status(31)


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
