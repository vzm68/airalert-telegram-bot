"""Poll alerts.in.ua and announce air-raid alerts: the start with its level, changes of the level and the end."""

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
# what the levels mean: https://kyivcity.gov.ua/news/zhovtiy_i_chervoniy_rivni_zagrozi_scho_zminitsya_u_stolitsi_z_10_veresnya/
RED, YELLOW = "red", "yellow"
LEVELS = {AlertStatus.RED: RED, AlertStatus.YELLOW: YELLOW}
STARTED = {
    RED: (
        "🔴 <b>Повітряна тривога! Червоний рівень</b>",
        "Загроза ракет або масованої атаки дронів. Негайно прямуйте в укриття!",
    ),
    YELLOW: ("🟡 <b>Повітряна тривога! Жовтий рівень</b>", "Загроза атаки дронів. Прямуйте в укриття."),
}
CHANGED = {
    RED: (
        "🔴 <b>Рівень тривоги підвищено до червоного!</b>",
        "Загроза ракет або масованої атаки дронів. Негайно прямуйте в укриття!",
    ),
    YELLOW: (
        "🟡 <b>Рівень тривоги знижено до жовтого</b>",
        "Тривога триває, лишається загроза дронів. Не виходьте з укриття до відбою.",
    ),
}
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
        level = LEVELS.get(status)  # a partial alert neither starts nor ends anything
        if not st["active"] and level:
            event = AlertEvent(region_uid=region.uid, region_name=region.name, started_at=now)
            session.add(event)
            await session.flush()
            await set_state(session, state_key(region.uid), {"active": True, "event_id": event.id, "level": level})
            await session.commit()
            log.info("Alert started: %s, %s", region.name, level)
            await _announce(app, region, now, *STARTED[level])
        elif st["active"] and level and level != st.get("level"):
            await set_state(session, state_key(region.uid), {**st, "level": level})
            await session.commit()
            log.info("Alert level: %s, %s", region.name, level)
            if st.get("level"):  # unknown if the alert began before the bot knew about levels
                await _announce(app, region, now, *CHANGED[level])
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


async def _announce(app: AppContext, region: AlertRegion, now: datetime, title: str, advice: str) -> None:
    local = now.astimezone(app.config.tz)
    await app.notifier.broadcast(f"{title}\n{html.escape(region.name)} · {local:%H:%M}\n\n{advice}")
