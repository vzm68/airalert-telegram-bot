from aiogram import Bot, Dispatcher

from bot.__main__ import setup_scheduler
from bot.config import Settings
from bot.context import AppContext
from bot.handlers import build_router
from bot.notify import Notifier
from bot.services.http import Http


async def test_app_wiring(sessionmaker, app_config):
    settings = Settings(bot_token="123:abc", _env_file=None)
    bot = Bot("123:abc")
    app = AppContext(
        settings=settings,
        config=app_config,
        bot=bot,
        sessionmaker=sessionmaker,
        http=Http(),
        notifier=Notifier(bot, [], []),
    )
    dp = Dispatcher(app=app)
    dp.include_router(build_router())
    sched = setup_scheduler(app)
    assert {j.id for j in sched.get_jobs()} == {
        "alerts",
        "pinger",
        "outages",
        "digest",
        "rewards",
        "rewards_catchup",
        "lottery",
        "lottery_catchup",
        "lottery_remind_0",
        "lottery_remind_1",
        "lottery_remind_2",
        "lottery_remind_3",
        "giveaways",
        "titles_summary",
        "reminders",
        *(f"wheel_{i}" for i in range(15)),
        "wheel_reveal",
        "roulette",
        "blackjack",
        "crash",
        "market",
        "bank",
        "bank_catchup",
        "levy",
        "cleanup",
        "debt_remind_0",
        "debt_remind_1",
        "box",
        "debts",
        "missed_titles",
        "heartbeat",
    }
    assert set(dp.resolve_used_update_types()) == {
        "message",
        "message_reaction",
        "callback_query",
        "my_chat_member",
        "channel_post",
    }
    build_router()._parent_router = None
    await bot.session.close()


def test_settings_split_lists(monkeypatch):
    monkeypatch.setenv("ADMINS", "1, 2")
    monkeypatch.setenv("CHATS", "-100500")
    s = Settings(bot_token="1:a", _env_file=None)
    assert s.admins == [1, 2] and s.chats == [-100500]
