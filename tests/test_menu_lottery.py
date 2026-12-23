"""/menu pages and the shared lottery panel, through the real dispatcher."""

from datetime import datetime, timedelta

from aiogram.methods import AnswerCallbackQuery, DeleteMessage, EditMessageText, SendMessage
from aiogram.types import Chat, Message

from bot.db.models import Member
from bot.handlers import menu
from bot.handlers.common import COMMANDS, HELP
from bot.handlers.lottery import remind_lottery
from bot.jobs.rewards import draw_lotteries
from tests.test_dispatch import ANNA, BOHDAN, CHAT, env, env_app  # noqa: F401


def shown(bot) -> Message:
    """The latest message with a keyboard, as Telegram would send it back with a button press."""
    sent = [c for c in bot.calls if isinstance(c, SendMessage)]
    return Message(message_id=bot.next_id, date=datetime.now(), chat=CHAT, text=sent[-1].text).as_(bot)


def buttons(call) -> dict[str, str]:
    return {b.text: b.callback_data for row in call.reply_markup.inline_keyboard for b in row}


def last(bot, kind):
    return next(c for c in reversed(bot.calls) if isinstance(c, kind))


async def test_every_menu_button_leads_somewhere(env):  # noqa: F811
    for section, (_, items) in menu.SECTIONS.items():
        assert section in dict(menu.ROOT)
        for page, _ in items:
            assert (page in menu.PAGES) != (page in menu.ACTIONS), page
    assert all(p in menu.SECTIONS or p in menu.PAGES for p, _ in menu.ROOT)
    assert all(f"/{c.command}" in HELP for c in COMMANDS if c.command != "help")
    assert len(HELP) < 4096


async def test_menu_pages_are_edited_in_place(env):  # noqa: F811
    bot, say, _ = env
    menu._menus.clear()
    await say(ANNA, "привіт")
    await say(ANNA, "/menu")
    msg = shown(bot)
    root = buttons(last(bot, SendMessage))
    sends = len([c for c in bot.calls if isinstance(c, SendMessage)])

    await bot.press(BOHDAN, msg, root["📊 Статистика"])
    stats = buttons(last(bot, EditMessageText))
    for text, data in stats.items():
        if text != "✖️ Закрити":
            await bot.press(ANNA, msg, data)
    await bot.press(ANNA, msg, stats["👤 Я"])
    assert "Аня" in last(bot, EditMessageText).text
    for page in ("alerts", "power", "outages", "discord", "help", "games", "home"):
        await bot.press(ANNA, msg, menu.MenuCb(page=page).pack())
        assert last(bot, EditMessageText).text
    assert len([c for c in bot.calls if isinstance(c, SendMessage)]) == sends

    await say(ANNA, "/menu")  # the older menu goes away
    assert last(bot, DeleteMessage).message_id == msg.message_id
    msg = shown(bot)
    await bot.press(ANNA, msg, menu.MenuCb(page="close").pack())
    assert last(bot, DeleteMessage).message_id == msg.message_id


async def test_menu_opens_games(env):  # noqa: F811
    bot, say, _ = env
    menu._menus.clear()
    await say(ANNA, "привіт")
    for page, expected in (
        ("daily", "Щоденний бонус"), ("slot", "🎰"), ("lottery", "Лотерея дня"), ("shop", "Магазин"),
        ("roulette", "улетка"), ("blackjack", "Блекджек"), ("bank", "Банк чату"),
    ):  # fmt: skip
        await say(ANNA, "/menu")
        msg = shown(bot)
        await bot.press(ANNA, msg, menu.MenuCb(page=page).pack())
        assert expected in last(bot, SendMessage).text, page
        assert any(isinstance(c, DeleteMessage) and c.message_id == msg.message_id for c in bot.calls), page
    await say(ANNA, "/menu")
    msg = shown(bot)
    for page, expected in (("daily", "вже забрано"), ("pole", "слова немає")):  # nothing to open: an alert
        await bot.press(ANNA, msg, menu.MenuCb(page=page).pack())
        answer = last(bot, AnswerCallbackQuery)
        assert answer.show_alert and (expected in answer.text or "уже забрано" in answer.text)


async def test_menu_is_closed_for_strangers(env):  # noqa: F811
    bot, _, _ = env
    foreign = Message(message_id=5, date=datetime.now(), chat=Chat(id=-5, type="supergroup"), text="x").as_(bot)
    await bot.press(ANNA, foreign, menu.MenuCb(page="stats").pack())
    assert not [c for c in bot.calls if isinstance(c, EditMessageText)]


async def test_lottery_panel(env, sessionmaker):  # noqa: F811
    bot, say, _ = env
    app = env_app(bot)
    await say(ANNA, "привіт")
    await say(BOHDAN, "привіт")
    await remind_lottery(app)
    assert not bot.calls  # nobody plays: no reminder

    await say(ANNA, "/lottery 2")
    first = shown(bot)
    assert "Аня — 2 квит. (шанс 100%)" in last(bot, SendMessage).text
    assert "ще один гравець" in last(bot, SendMessage).text

    await remind_lottery(app)
    second = shown(bot)
    assert "приєднуйся" in last(bot, SendMessage).text
    assert last(bot, DeleteMessage).message_id == first.message_id

    buy = buttons(last(bot, SendMessage))
    await bot.press(BOHDAN, second, next(d for t, d in buy.items() if t.startswith("🎟 1 ")))
    edited = last(bot, EditMessageText).text
    assert "Богдан — 1 квит." in edited and "ще один гравець" not in edited

    today = datetime.now(app.config.tz).date()
    await draw_lotteries(app, today)
    assert last(bot, DeleteMessage).message_id == second.message_id
    assert "Виграє" in bot.texts()[-1]
    sent = len(bot.calls)
    await draw_lotteries(app, today)
    assert len(bot.calls) == sent  # drawn once


async def test_only_player_gets_the_money_back(env, sessionmaker):  # noqa: F811
    bot, say, _ = env
    app = env_app(bot)
    await say(ANNA, "/lottery 3")
    old = buttons(last(bot, SendMessage))
    msg = shown(bot)
    await draw_lotteries(app, datetime.now(app.config.tz).date())
    assert "повернуто" in bot.texts()[-1]
    async with sessionmaker() as s:
        assert (await s.get(Member, (CHAT.id, ANNA.id))).balance == app.config.economy.start_balance
    yesterday = (datetime.now(app.config.tz).date() - timedelta(days=1)).isoformat()
    data = next(iter(old.values())).rsplit(":", 1)[0] + ":" + yesterday
    await bot.press(ANNA, msg, data)
    assert "вже закінчилась" in last(bot, AnswerCallbackQuery).text
