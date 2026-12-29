from __future__ import annotations

import asyncio
import html
import logging
from datetime import UTC, datetime

from aiogram import Router
from aiogram.enums import ChatAction
from aiogram.filters import Command, CommandObject
from aiogram.types import BufferedInputFile, Message

from bot.context import AppContext
from bot.db.state import get_state
from bot.digest import power_section
from bot.jobs.alerts import state_key as alert_key
from bot.services import camera
from bot.services.outages.service import format_place_schedule
from bot.services.tuya import format_readings

log = logging.getLogger(__name__)
router = Router(name="home")

ALERT_ICONS = {"red": "🔴 тривога, червоний рівень", "yellow": "🟡 тривога, жовтий рівень"}


@router.message(Command("cam", "cam1"), flags={"throttle": 15})
async def cam_cmd(message: Message, command: CommandObject, app: AppContext) -> None:
    cam = app.config.camera(command.args.strip() if command.args else None)
    if cam is None:
        await message.reply("📷 Камера не знайдена. Доступні: " + (", ".join(c.id for c in app.config.cameras) or "—"))
        return
    await message.bot.send_chat_action(message.chat.id, ChatAction.UPLOAD_PHOTO)
    try:
        data = await camera.snapshot(cam.url)
    except camera.CameraError as err:
        await message.reply(f"📷 {html.escape(cam.name)}: ❌ <code>{html.escape(str(err))}</code>")
        return
    await message.reply_photo(BufferedInputFile(data, f"{cam.id}.jpg"), caption=f"📷 {html.escape(cam.name)}")


@router.message(Command("camv", "cam1v"), flags={"throttle": 60})
async def camv_cmd(message: Message, command: CommandObject, app: AppContext) -> None:
    cam = app.config.camera(command.args.strip() if command.args else None)
    if cam is None:
        await message.reply("📹 Камера не знайдена")
        return
    status = await message.reply(f"📹 Записую 10 с з «{html.escape(cam.name)}»…")
    try:
        data = await camera.clip(cam.url, seconds=10)
    except camera.CameraError as err:
        await status.edit_text(f"📹 {html.escape(cam.name)}: ❌ <code>{html.escape(str(err))}</code>")
        return
    await message.reply_video(BufferedInputFile(data, f"{cam.id}.mp4"), caption=f"📹 {html.escape(cam.name)}")
    await status.delete()


async def sensors_text(app: AppContext) -> str:
    if not app.tuya.enabled:
        return "🌡 Tuya не налаштовано (немає TUYA_ACCESS_ID / TUYA_ACCESS_SECRET)"
    return format_readings(await app.tuya.read_places(app.config.places))


@router.message(Command("sensors"), flags={"throttle": 10})
async def sensors_cmd(message: Message, app: AppContext) -> None:
    await message.answer(await sensors_text(app))


async def outages_text(app: AppContext) -> str:
    places = [p for p in app.config.places if p.outage]
    if not places:
        return "🔌 Адреси з чергами не налаштовані"
    results = await asyncio.gather(*(app.outages.for_place(p) for p in places), return_exceptions=True)
    blocks = []
    for place, res in zip(places, results, strict=True):
        if isinstance(res, Exception):
            blocks.append(f"🔌 <b>{html.escape(place.name)}</b>: ❌ <code>{html.escape(str(res)[:150])}</code>")
        else:
            blocks.append(format_place_schedule(place, res))
    return "\n\n".join(blocks)


@router.message(Command("outages", "graph"), flags={"throttle": 5})
async def outages_cmd(message: Message, app: AppContext) -> None:
    await message.answer(await outages_text(app))


async def power_text(app: AppContext) -> str:
    return await power_section(app) or "💡 Немає адрес з IP для перевірки"


@router.message(Command("power", "light"))
async def power_cmd(message: Message, app: AppContext) -> None:
    await message.answer(await power_text(app))


async def alerts_text(app: AppContext) -> str:
    if not app.alerts.enabled:
        return "🚨 Немає ALERTS_TOKEN — моніторинг тривог вимкнено"
    lines = ["🚨 <b>Тривоги</b>"]
    async with app.sessionmaker() as session:
        for region in app.config.alerts.regions:
            st = await get_state(session, alert_key(region.uid), {"active": False})
            icon = ALERT_ICONS.get(st.get("level"), "🔴 тривога") if st["active"] else "🟢 тихо"
            lines.append(f"{html.escape(region.name)}: {icon}")
    lines.append(f"\n<i>Перевірено {datetime.now(UTC).astimezone(app.config.tz):%H:%M}</i>")
    lines.append('🗺 <a href="https://alerts.in.ua">Мапа тривог</a>')
    return "\n".join(lines)


@router.message(Command("alerts", "alert"))
async def alerts_cmd(message: Message, app: AppContext) -> None:
    await message.answer(await alerts_text(app), disable_web_page_preview=True)
