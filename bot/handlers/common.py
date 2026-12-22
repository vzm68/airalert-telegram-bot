from __future__ import annotations

from aiogram import Router
from aiogram.filters import Command, CommandStart
from aiogram.types import BotCommand, Message

router = Router(name="common")

# The "/" list in Telegram: only what is typed often. Everything else is in /menu and still works as a command.
COMMANDS = [
    BotCommand(command="menu", description="📋 Меню: погода, світло, статистика, ігри"),
    BotCommand(command="daily", description="🎁 Щоденний бонус (серія днів = більше)"),
    BotCommand(command="stats", description="👤 Моя статистика (або у відповідь — чужа)"),
    BotCommand(command="slot", description="🎰 Слот: /slot 5"),
    BotCommand(command="roulette", description="🎯 Рулетка для всього чату"),
    BotCommand(command="lottery", description="🎟 Лотерея дня"),
    BotCommand(command="duel", description="⚔️ Дуель на кубиках: /duel @user 10"),
    BotCommand(command="pay", description="💸 Переказ калетів: /pay @user 5"),
    BotCommand(command="remind", description="⏰ Нагадування: /remind 30m пральня"),
    BotCommand(command="random", description="🎁 Розіграш: /random 1h Пиво"),
    BotCommand(command="help", description="❓ Усі команди"),
]

HELP = (
    "🤖 <b>Що я вмію</b>\n\n"
    "📋 /menu — усе головне кнопками\n\n"
    "🏠 <b>Дім</b>\n"
    "/weather погода · /alerts тривоги · /power світло · /outages графіки · /sensors датчики · "
    "/cam фото · /camv відео\n\n"
    "💱 <b>Курси</b>\n"
    "/currency валюта · /crypto крипта (<code>/crypto SOL</code>)\n\n"
    "📊 <b>Статистика</b>\n"
    "/stats моя або у відповідь · /top активність · /chatstats чат · /rich багатії · /rep репутація · "
    "/titles титули · /day титули дня (<code>/day сніговик</code>)\n\n"
    "🎮 <b>Ігри та калети</b>\n"
    "/daily бонус дня · /slot слот · /roulette рулетка (на число: <code>/bet 17 5</code>) · /lottery лотерея · "
    "/pole поле чудес · /duel дуель · /random розіграш · /shop магазин · /balance баланс · /pay переказ\n\n"
    "🔔 <b>Інше</b>\n"
    "/remind нагадування · /reminders мої нагадування · /discord хто в Discord"
    + ("\n\nАвтоматично: тривоги, зміни світла, оновлення графіків, ранковий дайджест, вхід у голосові Discord.")
    + (
        "\n\n💰 Економіка: кожен починає з 10 калетів 💩. Щодня найактивніші отримують нагороду: "
        "🥇 +10 · 🥈 +5 · 🥉 +2. Стікери, гіфки та команди не рахуються."
        "\n⭐️ Репутація: реакції 👍 ❤️ 🔥 на чуже повідомлення дають автору +1, 👎 💩 — −1. "
        "Щоночі за активність: топ-3 +5 / +3 / +2, решта, хто писав, +1. "
        "Хто мовчав: −1, другий день поспіль −2, третій −3 і так далі, але не більше −5 на день."
    )
)


@router.message(CommandStart())
@router.message(Command("help"))
async def help_cmd(message: Message) -> None:
    await message.answer(HELP)
