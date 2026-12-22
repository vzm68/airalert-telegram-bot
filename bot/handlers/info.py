from __future__ import annotations

import html

from aiogram import Router
from aiogram.filters import Command, CommandObject
from aiogram.types import Message

from bot.context import AppContext
from bot.services.crypto import format_tickers

router = Router(name="info")


def _failed(what: str, err: Exception) -> str:
    return f"❌ {what}: <code>{html.escape(str(err))}</code>"


# *_text functions build the answer for both the command and the /menu page


async def weather_text(app: AppContext) -> str:
    try:
        return (await app.weather.today()).format()
    except Exception as err:  # noqa: BLE001
        return _failed("Погода недоступна", err)


async def currency_text(app: AppContext) -> str:
    try:
        return (await app.currency.rates()).format()
    except Exception as err:  # noqa: BLE001
        return _failed("Курси недоступні", err)


async def crypto_text(app: AppContext, args: str | None = None) -> str:
    try:
        if not args:
            return format_tickers(await app.crypto.tickers(app.config.crypto.symbols))
        symbol = app.crypto.normalize(args.split()[0])
        if not symbol:
            return "🤔 Вкажи тікер, наприклад <code>/crypto SOL</code>"
        ticker = await app.crypto.ticker(symbol)
        return ticker.format() if ticker else f"🦉 Не знайшов <b>{html.escape(symbol)}</b> на Binance"
    except Exception as err:  # noqa: BLE001
        return _failed("Крипта недоступна", err)


async def discord_text(app: AppContext) -> str:
    bridge = app.discord
    if bridge is None:
        return "🎮 Discord не підключено (немає DISCORD_TOKEN)"
    snap = bridge.snapshot()
    if snap is None:
        reason = bridge.error or "ще підключаюсь, спробуй за хвилину"
        return f"🎮 Discord недоступний: {html.escape(reason)}"
    return snap.format()


@router.message(Command("weather"), flags={"throttle": 5})
async def weather_cmd(message: Message, app: AppContext) -> None:
    await message.answer(await weather_text(app))


@router.message(Command("currency", "rates", "usd"), flags={"throttle": 5})
async def currency_cmd(message: Message, app: AppContext) -> None:
    await message.answer(await currency_text(app))


@router.message(Command("crypto", "price"), flags={"throttle": 5})
async def crypto_cmd(message: Message, command: CommandObject, app: AppContext) -> None:
    await message.answer(await crypto_text(app, command.args))


@router.message(Command("discord", "ds"), flags={"throttle": 5})
async def discord_cmd(message: Message, app: AppContext) -> None:
    await message.answer(await discord_text(app))
