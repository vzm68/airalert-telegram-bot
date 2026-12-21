from __future__ import annotations

from aiogram import Router
from aiogram.filters import Command, CommandStart
from aiogram.types import BotCommand, Message

router = Router(name="common")

COMMANDS = [
    BotCommand(command="weather", description="Погода"),
    BotCommand(command="currency", description="Курси валют (НБУ, Моно)"),
    BotCommand(command="crypto", description="Крипта, /crypto SOL - конкретна монета"),
    BotCommand(command="alerts", description="Стан тривог"),
    BotCommand(command="power", description="Доступність обладнання"),
    BotCommand(command="outages", description="Графіки відключень"),
    BotCommand(command="sensors", description="Датчики температури"),
    BotCommand(command="cam", description="Фото з камери"),
    BotCommand(command="camv", description="Відео з камери (10 с)"),
    BotCommand(command="discord", description="🎮 Хто зараз у Discord"),
    BotCommand(command="stats", description="Моя статистика (або у відповідь — чужа)"),
    BotCommand(command="top", description="Рейтинг активності: день / тиждень / місяць / все"),
    BotCommand(command="chatstats", description="Статистика чату"),
    BotCommand(command="balance", description="Баланс калетів 💩"),
    BotCommand(command="pay", description="Переказ калетів 💩"),
    BotCommand(command="rich", description="Найбагатші"),
    BotCommand(command="rep", description="Рейтинг репутації"),
    BotCommand(command="titles", description="Титули за репутацією"),
    BotCommand(command="daily", description="🎁 Щоденний бонус (серія днів = більше)"),
    BotCommand(command="remind", description="⏰ Нагадування: /remind 30m пральня"),
    BotCommand(command="reminders", description="Мої нагадування"),
    BotCommand(command="pole", description="🎡 Поле чудес: поточне слово"),
    BotCommand(command="day", description="🎖 Титул дня: /day сніговик (або «Хто сніговик дня?»)"),
    BotCommand(command="shop", description="Магазин за калети 💩"),
    BotCommand(command="slot", description="🎰 Слот: /slot 5"),
    BotCommand(command="duel", description="⚔️ Дуель на кубиках: /duel @user 10"),
    BotCommand(command="lottery", description="🎟 Лотерея дня: /lottery 3"),
    BotCommand(command="random", description="🎁 Розіграш: /random 1h Пиво"),
    BotCommand(command="help", description="Довідка"),
]

HELP = (
    "🤖 <b>Що я вмію</b>\n"
    + "\n".join(f"/{c.command} - {c.description}" for c in COMMANDS)
    + ("\n\nАвтоматично: тривоги, зміни світла, оновлення графіків, ранковий дайджест, вхід у голосові Discord.")
    + (
        "\n\n💰 Економіка: кожен починає з 10 калетів 💩. Щодня найактивніші отримують нагороду: "
        "🥇 +10 · 🥈 +5 · 🥉 +2. Стікери, гіфки та команди не рахуються."
        "\n⭐️ Репутація: реакції 👍 ❤️ 🔥 на чуже повідомлення дають автору +1, 👎 💩 — −1."
    )
)


@router.message(CommandStart())
@router.message(Command("help"))
async def help_cmd(message: Message) -> None:
    await message.answer(HELP)
