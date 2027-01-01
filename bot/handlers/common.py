from __future__ import annotations

from aiogram import Router
from aiogram.filters import Command, CommandStart
from aiogram.types import BotCommand, Message

router = Router(name="common")

# The "/" list in Telegram: only what is typed often. Everything else is in /menu and still works as a command.
COMMANDS = [
    BotCommand(command="menu", description="📋 Меню: погода, світло, статистика, ігри"),
    BotCommand(command="stats", description="👤 Моя статистика (або у відповідь — чужа)"),
    BotCommand(command="slot", description="🎰 Слот: /slot 5"),
    BotCommand(command="roulette", description="🎯 Рулетка для всього чату"),
    BotCommand(command="blackjack", description="🃏 Блекджек для всього чату"),
    BotCommand(command="crash", description="🚀 Краш: забери, доки не вибухнуло"),
    BotCommand(command="exchange", description="📊 Біржа: курс вище чи нижче?"),
    BotCommand(command="lottery", description="🎟 Лотерея дня"),
    BotCommand(command="duel", description="⚔️ Дуель на кубиках: /duel @user 10"),
    BotCommand(command="bank", description="🏦 Банк чату: позики й депозити"),
    BotCommand(command="pay", description="💸 Переказ калетів: /pay @user 5"),
    BotCommand(command="borrow", description="🤝 Позичити в учасника: /borrow @user 30"),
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
    "/stats моя або у відповідь · /top активність (<code>/top слова</code> — поле чудес) · /chatstats чат · "
    "/rich багатії · /rep репутація · "
    "/titles титули · /day титули дня (<code>/day сніговик</code>, 1 калет)\n\n"
    "🎮 <b>Ігри та калети</b>\n"
    "/slot слот · /roulette рулетка (на число: <code>/bet 17 5</code>) · /blackjack блекджек · "
    "/crash краш · /exchange біржа · "
    "/lottery лотерея · /pole поле чудес · /duel дуель · /random розіграш · /shop магазин · "
    "/balance баланс · /pay переказ · /borrow позичити в учасника (<code>/borrow @user 30</code>) · "
    "/bank банк (<code>/loan 30</code> позичити, <code>/repay 20</code> повернути частину, "
    "<code>/deposit 30</code> на депозит, <code>/withdraw</code> зняти)\n\n"
    "💬 Без «/», просто словом: баланс, рейтинг, топ чату, топ дня, топ слів, багаті, стата, рулетка, 21, краш, "
    "біржа, слот, банк, озвуч (у відповідь на голосове)\n\n"
    "🔔 <b>Інше</b>\n"
    "/remind нагадування · /reminders мої нагадування · /discord хто в Discord · "
    "/say у відповідь на голосове: бот програє його в Discord (3 калети)"
    + ("\n\nАвтоматично: тривоги, зміни світла, оновлення графіків, ранковий дайджест, вхід у голосові Discord.")
    + (
        "\n\n💰 Економіка: кожен починає з 10 калетів 💩. Щодня найактивніші отримують нагороду: "
        "🥇 +10 · 🥈 +5 · 🥉 +3, решта, хто писав, +1. "
        "Перше повідомлення дня приносить бонус 1–3 і ще до +7 за дні поспіль (бот ставить 🎉). "
        "Стікери, самі емодзі та команди не рахуються, "
        "а за спам гіфками чи короткими повідомленнями бот певний час не рахує нічого."
        "\n🏦 Програне в іграх, комісії та покупки в магазині йдуть у банк чату, з нього платяться виграші. "
        "Позика на 7 днів, комісія 20%, ліміт залежить від титулу (/titles), у його межах можна добирати. "
        "Депозит: +15% за тиждень, "
        "але якщо каса порожня, виплати доведеться почекати. "
        "В учасників можна позичити без відсотків, повертати через /pay."
        "\n🎁 Двічі на день у випадковий час з'являється скринька: хто перший натисне, забирає 1–7 калетів."
        "\n⭐️ Репутація: реакції 👍 ❤️ 🔥 на чуже повідомлення дають автору +1, 👎 💩 — −1. "
        "Щоночі за активність: топ-3 +10 / +5 / +3, решта, хто писав, +1. "
        "Хто мовчав: −1, другий день поспіль −2, третій −3 і так далі, але не більше −5 на день."
    )
)


@router.message(CommandStart())
@router.message(Command("help"))
async def help_cmd(message: Message) -> None:
    await message.answer(HELP)
