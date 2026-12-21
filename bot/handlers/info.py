from __future__ import annotations

import html

from aiogram import Router
from aiogram.filters import Command, CommandObject
from aiogram.types import Message

from bot.context import AppContext
from bot.services.crypto import format_tickers

router = Router(name="info")


@router.message(Command("weather"), flags={"throttle": 5})
async def weather_cmd(message: Message, app: AppContext) -> None:
    try:
        await message.answer((await app.weather.today()).format())
    except Exception as err:  # noqa: BLE001
        await message.answer(f"❌ Погода недоступна: <code>{html.escape(str(err))}</code>")


@router.message(Command("currency", "rates", "usd"), flags={"throttle": 5})
async def currency_cmd(message: Message, app: AppContext) -> None:
    try:
        await message.answer((await app.currency.rates()).format())
    except Exception as err:  # noqa: BLE001
        await message.answer(f"❌ Курси недоступні: <code>{html.escape(str(err))}</code>")


@router.message(Command("crypto", "price"), flags={"throttle": 5})
async def crypto_cmd(message: Message, command: CommandObject, app: AppContext) -> None:
    try:
        if command.args:
            symbol = app.crypto.normalize(command.args.split()[0])
            if not symbol:
                await message.reply("🤔 Вкажи тікер, наприклад <code>/crypto SOL</code>")
                return
            ticker = await app.crypto.ticker(symbol)
            text = ticker.format() if ticker else f"🦉 Не знайшов <b>{html.escape(symbol)}</b> на Binance"
            await message.reply(text)
        else:
            await message.answer(format_tickers(await app.crypto.tickers(app.config.crypto.symbols)))
    except Exception as err:  # noqa: BLE001
        await message.answer(f"❌ Крипта недоступна: <code>{html.escape(str(err))}</code>")


@router.message(Command("discord", "ds"), flags={"throttle": 5})
async def discord_cmd(message: Message, app: AppContext) -> None:
    bridge = app.discord
    if bridge is None:
        await message.answer("🎮 Discord не підключено (немає DISCORD_TOKEN)")
        return
    snap = bridge.snapshot()
    if snap is None:
        reason = bridge.error or "ще підключаюсь, спробуй за хвилину"
        await message.answer(f"🎮 Discord недоступний: {html.escape(reason)}")
        return
    await message.answer(snap.format())
