"""End-to-end: feed fake Telegram updates through the real dispatcher and check replies."""

from datetime import UTC, datetime

import pytest
from aiogram import Bot, Dispatcher
from aiogram.methods import TelegramMethod
from aiogram.types import Chat, Message, MessageReactionUpdated, ReactionTypeEmoji, Update, User

from bot.config import Settings
from bot.context import AppContext
from bot.db.models import Member
from bot.handlers import build_router
from bot.middlewares.stats import StatsMiddleware
from bot.notify import Notifier
from bot.services.http import Http

CHAT = Chat(id=-100777, type="supergroup", title="Test")
ANNA = User(id=1, is_bot=False, first_name="Аня", username="anna")
BOHDAN = User(id=2, is_bot=False, first_name="Богдан", username="bohdan")


class RecordingBot(Bot):
    def __init__(self):
        super().__init__("123:abc")
        self.calls: list[TelegramMethod] = []

    next_id = 50_000
    dice_values: list[int] = []

    async def __call__(self, method, request_timeout=None):
        from aiogram.methods import SendDice, SendMessage
        from aiogram.types import Dice

        self.calls.append(method)
        if isinstance(method, SendMessage | SendDice):
            self.next_id += 1
            dice = (
                Dice(emoji=method.emoji or "🎲", value=self.dice_values.pop(0))
                if isinstance(method, SendDice)
                else None
            )
            return Message(
                message_id=self.next_id, date=datetime.now(UTC), chat=Chat(id=method.chat_id, type="supergroup"),
                text=getattr(method, "text", None), dice=dice,
            ).as_(self)  # fmt: skip
        return True

    def texts(self) -> list[str]:
        return [getattr(c, "text", "") or "" for c in self.calls]


@pytest.fixture
async def env(sessionmaker, app_config):
    from bot.handlers import reactions

    reactions._last_announce.clear()  # title announcement cooldown is module state
    bot = RecordingBot()
    settings = Settings(bot_token="123:abc", chats=[CHAT.id], admins=[1], _env_file=None)
    app = AppContext(
        settings=settings, config=app_config, bot=bot, sessionmaker=sessionmaker,
        http=Http(), notifier=Notifier(bot, settings.chats, settings.admins),
    )  # fmt: skip
    bot._app = app
    dp = Dispatcher(app=app)
    dp.message.outer_middleware(StatsMiddleware())
    dp.include_router(build_router())
    counter = iter(range(1, 10_000))

    async def say(user, text, chat=CHAT):
        msg = Message(message_id=next(counter), date=datetime.now(UTC), chat=chat, from_user=user, text=text)
        await dp.feed_update(bot, Update(update_id=msg.message_id, message=msg))
        return msg

    async def react(user, msg, emoji):
        ev = MessageReactionUpdated(
            chat=CHAT, message_id=msg.message_id, date=datetime.now(UTC), user=user,
            old_reaction=[], new_reaction=[ReactionTypeEmoji(emoji=emoji)] if emoji else [],
        )  # fmt: skip
        await dp.feed_update(bot, Update(update_id=10_000 + msg.message_id, message_reaction=ev))

    async def press(user, msg, data):
        from aiogram.types import CallbackQuery

        cb = CallbackQuery(id=str(next(counter)), from_user=user, chat_instance="x", message=msg, data=data)
        await dp.feed_update(bot, Update(update_id=20_000 + next(counter), callback_query=cb))

    bot.press = press
    yield bot, say, react
    build_router()._parent_router = None  # allow the next test's dispatcher to attach it
    await bot.session.close()


async def test_group_flow(env):
    bot, say, react = env
    m = await say(ANNA, "привіт")
    await say(ANNA, "як справи")
    await say(BOHDAN, "норм")
    await react(BOHDAN, m, "🔥")

    await say(ANNA, "/stats")
    stats = bot.texts()[-1]
    assert "Аня" in stats and "сьогодні: <b>2</b>" in stats and "Репутація: <b>+1</b>" in stats
    assert "10 калетів" in stats

    await say(ANNA, "/pay @bohdan 3")
    assert "Богдан" in bot.texts()[-1] and "Залишок: 7 калетів" in bot.texts()[-1]

    await say(BOHDAN, "/balance")
    assert "13 калетів" in bot.texts()[-1]

    await say(BOHDAN, "/top")
    top = bot.texts()[-1]
    assert top.index("Аня") < top.index("Богдан") and "👈" in top

    await say(ANNA, "/rep")
    assert "Аня — +1" in bot.texts()[-1]

    await say(ANNA, "/chatstats")
    assert "Сьогодні: <b>3</b>" in bot.texts()[-1]

    # commands are not counted as messages
    await say(ANNA, "/stats")
    assert "сьогодні: <b>2</b>" in bot.texts()[-1]


async def test_ignores_unknown_chats(env, sessionmaker):
    bot, say, _ = env
    stranger = Chat(id=-1, type="group", title="Other")
    await say(ANNA, "hello", chat=stranger)
    await say(ANNA, "/stats", chat=stranger)
    assert bot.calls == []
    async with sessionmaker() as s:
        assert await s.get(Member, (stranger.id, ANNA.id)) is None


def buttons(call) -> list[str]:
    return [b.callback_data for row in call.reply_markup.inline_keyboard for b in row]


def as_message(call) -> Message:
    return Message(message_id=999, date=datetime.now(UTC), chat=CHAT, text=call.text)


async def test_shop_flow(env, monkeypatch):
    bot, say, _ = env
    await say(ANNA, "привіт")
    await say(BOHDAN, "привіт")
    await say(ANNA, "/additem 4 x1 Пиво від Ані")  # Anna is admin
    assert "Додано" in bot.texts()[-1]
    await say(BOHDAN, "/shop")
    shop_msg = bot.calls[-1]
    ask = buttons(shop_msg)[0]
    await bot.press(BOHDAN, as_message(shop_msg), ask)
    confirm = next(c for c in reversed(bot.calls) if getattr(c, "reply_markup", None) and "купити" in (c.text or ""))
    buy, _no = buttons(confirm)
    await bot.press(ANNA, as_message(confirm), buy)  # not Anna's purchase
    assert "не твоя" in (bot.calls[-1].text or "")
    await bot.press(BOHDAN, as_message(confirm), buy)
    assert any("купує «Пиво від Ані»" in (getattr(c, "text", "") or "") for c in bot.calls)
    assert any("Покупка" in (getattr(c, "text", "") or "") for c in bot.calls)  # admin notified
    await say(BOHDAN, "/balance")
    assert "6 калетів" in bot.texts()[-1]


async def test_slot_flow(env, monkeypatch):
    from bot.handlers import games as games_handlers

    monkeypatch.setattr(games_handlers, "DICE_ANIMATION", 0)
    bot, say, _ = env
    await say(ANNA, "привіт")
    bot.dice_values[:] = [64]  # jackpot
    await say(ANNA, "/slot 2")
    assert "ДЖЕКПОТ" in bot.texts()[-1] and "38 калетів" in bot.texts()[-1]  # 10 - 2 + 30
    bot.dice_values[:] = [2]  # bar bar grapes? -> pair
    await say(ANNA, "/slot 100")
    assert "Ставка від" in bot.texts()[-1]


async def test_duel_flow(env, monkeypatch):
    from bot.handlers import games as games_handlers

    monkeypatch.setattr(games_handlers, "DICE_ANIMATION", 0)
    bot, say, _ = env
    await say(ANNA, "привіт")
    await say(BOHDAN, "привіт")
    await say(ANNA, "/duel @bohdan 5")
    challenge = bot.calls[-1]
    accept, _decline = buttons(challenge)
    await bot.press(ANNA, as_message(challenge), accept)
    assert "Прийняти може лише" in (bot.calls[-1].text or "")
    bot.dice_values[:] = [3, 3, 6, 2]  # draw, then Anna wins
    await bot.press(BOHDAN, as_message(challenge), accept)
    final = bot.texts()[-1]
    assert "Аня" in final and "перемагає (6 : 2)" in final
    await say(BOHDAN, "/balance")
    assert "5 калетів" in bot.texts()[-1]
    await say(ANNA, "/balance")
    assert "14 калетів" in bot.texts()[-1]  # 10 - 5 + 9


async def test_giveaway_flow(env, sessionmaker, app_config):
    from bot.db.models import Giveaway
    from bot.handlers.giveaway import finish_due_giveaways

    bot, say, _ = env
    await say(ANNA, "/random 1m Сюрстремінг")
    post = bot.calls[-1]
    join = buttons(post)[0]
    await bot.press(BOHDAN, as_message(post), join)
    assert "Учасники (1): Богдан" in bot.calls[-1].text
    # time passes
    async with sessionmaker() as s:
        g = (await s.scalars(Giveaway.__table__.select())).first()
        row = await s.get(Giveaway, g)
        row.ends_at = datetime(2000, 1, 1, tzinfo=UTC)
        await s.commit()
    app = env_app(bot)
    await finish_due_giveaways(app)
    assert any("Вітаємо!" in t and "Богдан" in t for t in bot.texts())


def env_app(bot):
    return bot._app


async def test_duel_refunds_when_telegram_fails(env, monkeypatch):
    from aiogram.exceptions import TelegramRetryAfter
    from aiogram.methods import SendDice

    from bot.handlers import games as games_handlers

    monkeypatch.setattr(games_handlers, "DICE_ANIMATION", 0)
    bot, say, _ = env
    await say(ANNA, "привіт")
    await say(BOHDAN, "привіт")
    await say(ANNA, "/duel @bohdan 4")
    accept, _ = buttons(bot.calls[-1])
    challenge = bot.calls[-1]

    original = type(bot).__call__

    async def flaky(self, method, request_timeout=None):
        if isinstance(method, SendDice):
            raise TelegramRetryAfter(method=method, message="Too Many Requests", retry_after=10)
        return await original(self, method, request_timeout)

    monkeypatch.setattr(type(bot), "__call__", flaky)
    await bot.press(BOHDAN, as_message(challenge), accept)
    assert "ставки повернуто" in bot.texts()[-1]
    monkeypatch.setattr(type(bot), "__call__", original)
    for user in (ANNA, BOHDAN):
        await say(user, "/balance")
        assert "10 калетів" in bot.texts()[-1]


async def test_retry_after_middleware(monkeypatch):
    from aiogram.exceptions import TelegramRetryAfter
    from aiogram.methods import SendMessage

    from bot.middlewares import retry

    monkeypatch.setattr(retry.asyncio, "sleep", _no_sleep)
    calls = []

    async def make_request(bot, method):
        calls.append(1)
        if len(calls) < 3:
            raise TelegramRetryAfter(method=method, message="flood", retry_after=5)
        return "ok"

    mw = retry.RetryAfterMiddleware(attempts=4)
    assert await mw(make_request, None, SendMessage(chat_id=1, text="x")) == "ok"
    assert len(calls) == 3
    calls.clear()
    long_wait = retry.RetryAfterMiddleware(max_wait=1)
    with pytest.raises(TelegramRetryAfter):
        await long_wait(make_request, None, SendMessage(chat_id=1, text="x"))


async def _no_sleep(_seconds):
    return None
