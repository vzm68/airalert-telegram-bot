"""Poll alerts.in.ua and announce start/end of air-raid alerts."""

from __future__ import annotations

import html
import logging
from datetime import UTC, datetime

from bot.config import AlertRegion
from bot.context import AppContext
from bot.db.models import AlertEvent
from bot.db.state import get_state, set_state
from bot.services.alerts import AlertStatus
from bot.utils import human_duration

log = logging.getLogger(__name__)
COMPONENT = "Тривоги (alerts.in.ua)"


def state_key(uid: int) -> str:
    return f"alert:{uid}"


async def check_alerts(app: AppContext) -> None:
    if not app.alerts.enabled:
        return
    ok = True
    for region in app.config.alerts.regions:
        try:
            status = await app.alerts.status(region.uid)
        except Exception as err:  # noqa: BLE001
            ok = False
            await app.notifier.failure(COMPONENT, err)
            continue
        await _apply(app, region, status)
    if ok:
        await app.notifier.recovered(COMPONENT)


async def _apply(app: AppContext, region: AlertRegion, status: AlertStatus) -> None:
    now = datetime.now(UTC)
    async with app.sessionmaker() as session:
        st = await get_state(session, state_key(region.uid), {"active": False})
        if not st["active"] and status == AlertStatus.ACTIVE:
            event = AlertEvent(region_uid=region.uid, region_name=region.name, started_at=now)
            session.add(event)
            await session.flush()
            await set_state(session, state_key(region.uid), {"active": True, "event_id": event.id})
            await session.commit()
            local = now.astimezone(app.config.tz)
            log.info("Alert started: %s", region.name)
            await app.notifier.broadcast(
                f"🚨 <b>Повітряна тривога!</b>\n{html.escape(region.name)} · {local:%H:%M}\n\nПрямуйте в укриття."
            )
        elif st["active"] and status == AlertStatus.NONE:
            event = await session.get(AlertEvent, st.get("event_id")) if st.get("event_id") else None
            duration = ""
            if event is not None:
                event.ended_at = now
                started = event.started_at if event.started_at.tzinfo else event.started_at.replace(tzinfo=UTC)
                duration = f"\nТривалість: <b>{human_duration(now - started)}</b> ⏱"
            await set_state(session, state_key(region.uid), {"active": False})
            await session.commit()
            log.info("Alert ended: %s", region.name)
            await app.notifier.broadcast(f"✅ <b>Відбій тривоги</b>\n{html.escape(region.name)}{duration}")
