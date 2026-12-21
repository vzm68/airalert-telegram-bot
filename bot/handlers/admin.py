from __future__ import annotations

import asyncio
import html

from aiogram import Router
from aiogram.filters import Command, CommandObject
from aiogram.types import Message

from bot.context import AppContext
from bot.digest import build_digest
from bot.filters import IsAdmin
from bot.services import camera
from bot.services.system import system_status

router = Router(name="admin")
router.message.filter(IsAdmin())


@router.message(Command("chatid"))
async def chatid_cmd(message: Message) -> None:
    await message.reply(f"chat id: <code>{message.chat.id}</code>\nuser id: <code>{message.from_user.id}</code>")


@router.message(Command("system"))
async def system_cmd(message: Message) -> None:
    await message.answer(await asyncio.to_thread(system_status))


@router.message(Command("digest"))
async def digest_cmd(message: Message, app: AppContext) -> None:
    await message.answer(await build_digest(app), disable_web_page_preview=True)


@router.message(Command("camcheck"))
async def camcheck_cmd(message: Message, command: CommandObject, app: AppContext) -> None:
    cams = [app.config.camera(command.args.strip())] if command.args else app.config.cameras
    if not cams or cams == [None]:
        await message.reply("📷 Камери не налаштовані")
        return
    lines = []
    for cam in cams:
        try:
            info = await camera.probe(cam.url)
            lines.append(f"✅ <b>{html.escape(cam.name)}</b>\n<code>{html.escape(info)}</code>")
        except camera.CameraError as err:
            lines.append(f"❌ <b>{html.escape(cam.name)}</b>\n<code>{html.escape(str(err))}</code>")
    await message.answer("\n\n".join(lines))
