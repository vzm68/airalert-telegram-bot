"""End-to-end: feed fake Telegram updates through the real dispatcher and check replies."""

from datetime import UTC, datetime

import pytest
from aiogram import Bot, Dispatcher
from aiogram.methods import DeleteMessage, EditMessageText, SendMessage, TelegramMethod
from aiogram.types import Chat, Message, MessageReactionUpdated, ReactionTypeEmoji, Update, User

from bot.config import Settings
from bot.context import AppContext
from bot.db.models import Member
from bot.handlers import build_router
from bot.handlers import games as games_handlers
from bot.middlewares.stats import StatsMiddleware
from bot.middlewares.words import WordsMiddleware
from bot.notify import Notifier
from bot.services import games as games_service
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
        async def through_cleaner(bot, method):
            return await self._app.cleaner.on_request(self._record, bot, method)

        return await self._app.latest.on_request(through_cleaner, self, method)

    async def _record(self, _bot, method):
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
async def env(sessionmaker, app_config, monkeypatch):
    from bot.handlers import reactions

    reactions._missed.clear()
    reactions._last_restriction.clear()
    reactions._last_announce.clear()  # title announcement cooldown is module state
    games_handlers.SLOTS.clear()
    monkeypatch.setattr(games_handlers, "DUEL_SUSPENSE", 0)
    bot = RecordingBot()
    settings = Settings(bot_token="123:abc", chats=[CHAT.id], admins=[1], _env_file=None)
    app = AppContext(
        settings=settings, config=app_config, bot=bot, sessionmaker=sessionmaker,
        http=Http(), notifier=Notifier(bot, settings.chats, settings.admins),
    )  # fmt: skip
    bot._app = app
    dp = bot._dp = Dispatcher(app=app)
    dp.message.outer_middleware(app.latest.on_message)
    dp.message.outer_middleware(StatsMiddleware())
    dp.message.outer_middleware(WordsMiddleware())
    dp.message.outer_middleware(app.cleaner.on_message)
    dp.callback_query.outer_middleware(app.cleaner.on_callback)
    dp.include_router(build_router())
    counter = iter(range(1, 10_000))

    async def say(user, text, chat=CHAT, reply_to=None):
        msg = Message(
            message_id=next(counter), date=datetime.now(UTC), chat=chat, from_user=user, text=text,
            reply_to_message=reply_to,
        )  # fmt: skip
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
    for task in list(games_handlers._background):
        task.cancel()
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


async def test_spam_is_warned_and_not_counted(env):
    bot, say, _ = env
    for _i in range(9):
        await say(ANNA, "ок")
    assert len([t for t in bot.texts() if "Досить спамити" in t]) == 1
    await say(ANNA, "/stats")  # commands still work
    assert "сьогодні: <b>5</b>" in bot.texts()[-1]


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
    shop_msg = next(c for c in reversed(bot.calls) if isinstance(c, SendMessage))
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


def as_sent(bot, call) -> Message:
    """Like as_message, but for the latest message the bot has sent (its real id matters)."""
    return Message(message_id=bot.next_id, date=datetime.now(UTC), chat=CHAT, text=call.text)


def sent_count(bot) -> int:
    return sum(isinstance(c, SendMessage) for c in bot.calls)


def edits(bot) -> list[str]:
    return [c.text for c in bot.calls if isinstance(c, EditMessageText)]


async def balance_of(sessionmaker, user) -> int:
    async with sessionmaker() as s:
        return (await s.get(Member, (CHAT.id, user.id))).balance


async def test_slot_panel(env, monkeypatch, sessionmaker, app_config):
    monkeypatch.setattr(app_config.games.slot, "spin_seconds", 0)
    spins = iter([2, 43, 64])  # pair, three lemons, 777
    monkeypatch.setattr(games_service, "slot_spin", lambda: next(spins))
    bot, say, _ = env
    await say(ANNA, "привіт")
    before = sent_count(bot)
    cmd = await say(ANNA, "/slot 2")
    call = next(c for c in reversed(bot.calls) if isinstance(c, SendMessage))
    assert "ставка повернулась" in call.text
    assert any(isinstance(c, DeleteMessage) and c.message_id == cmd.message_id for c in bot.calls)
    panel = as_sent(bot, call)
    spin, less, more, close = buttons(call)

    await bot.press(BOHDAN, panel, spin)
    assert "не твій автомат" in bot.calls[-1].text
    await bot.press(ANNA, panel, spin)
    assert "ТРИ В РЯД" in edits(bot)[-1] and "🍋 🍋 🍋" in edits(bot)[-1]
    assert await balance_of(sessionmaker, ANNA) == 14  # 10 - 2 + 6
    assert sent_count(bot) == before + 1  # still a single message

    await bot.press(ANNA, panel, more)
    assert "ставка 5" in edits(bot)[-1]
    await bot.press(ANNA, panel, less)
    assert "ставка 2" in edits(bot)[-1]
    await bot.press(ANNA, panel, spin)
    assert "ДЖЕКПОТ" in edits(bot)[-1]
    assert "ДЖЕКПОТ" in bot.texts()[-1] and sent_count(bot) == before + 2  # announced to the chat
    assert await balance_of(sessionmaker, ANNA) == 42

    await bot.press(ANNA, panel, close)
    assert "спінів 3, за гру +32" in edits(bot)[-1]
    assert bot.calls[-1].reply_markup is None


async def test_slot_limits(env, monkeypatch, sessionmaker):
    monkeypatch.setattr(games_service, "slot_spin", lambda: 5)  # 🍇 in the second reel only: a pair
    bot, say, _ = env
    await say(ANNA, "/slot 100")
    assert "Ставка від" in bot.texts()[-1]
    await say(ANNA, "/slot 10")
    call = next(c for c in reversed(bot.calls) if isinstance(c, SendMessage))
    panel, spin = as_sent(bot, call), buttons(call)[0]
    n = len(edits(bot))
    await bot.press(ANNA, panel, spin)
    assert "Не так швидко" in bot.calls[-1].text and len(edits(bot)) == n
    # not enough money: a private alert, no chat message
    async with sessionmaker() as s:
        (await s.get(Member, (CHAT.id, ANNA.id))).balance = 3
        await s.commit()
    next(iter(games_handlers.SLOTS.values())).last_spin = float("-inf")
    await bot.press(ANNA, panel, spin)
    assert bot.calls[-1].show_alert and "Недостатньо" in bot.calls[-1].text
    assert await balance_of(sessionmaker, ANNA) == 3


async def test_slot_survives_restart_and_closes_when_idle(env, monkeypatch, sessionmaker, app_config):
    monkeypatch.setattr(games_service, "slot_spin", lambda: 64)
    bot, say, _ = env
    await say(ANNA, "/slot")  # opens without spinning
    call = next(c for c in reversed(bot.calls) if isinstance(c, SendMessage))
    assert await balance_of(sessionmaker, ANNA) == 10
    games_handlers.SLOTS.clear()  # restart
    await bot.press(ANNA, as_sent(bot, call), buttons(call)[0])
    assert "ДЖЕКПОТ" in edits(bot)[-1]
    assert await balance_of(sessionmaker, ANNA) == 24

    panel = next(iter(games_handlers.SLOTS.values()))
    panel.touched -= app_config.games.slot.idle_seconds + 1
    await games_handlers._slot_watch(bot, panel, env_app(bot))
    assert "награвся" in edits(bot)[-1] and not games_handlers.SLOTS


async def start_duel(bot, say, bet):
    await say(ANNA, "привіт")
    await say(BOHDAN, "привіт")
    await say(ANNA, f"/duel @bohdan {bet}")
    challenge = next(c for c in reversed(bot.calls) if isinstance(c, SendMessage))
    return challenge, *buttons(challenge)


async def test_duel_flow(env, monkeypatch, sessionmaker):
    bot, say, _ = env
    challenge, accept, _decline = await start_duel(bot, say, 5)
    before = sent_count(bot)
    await bot.press(ANNA, as_message(challenge), accept)
    assert "Прийняти може лише" in (bot.calls[-1].text or "")
    monkeypatch.setattr(games_service, "duel_rolls", lambda: [(3, 3), (6, 2)])  # draw, then Anna wins
    await bot.press(BOHDAN, as_message(challenge), accept)
    final = edits(bot)[-1]
    assert "нічия" in final and "<b>6</b> : <b>2</b>" in final and "перемагає" in final
    assert sent_count(bot) == before  # everything happens in the challenge message
    assert await balance_of(sessionmaker, ANNA) == 14  # 10 - 5 + 9
    assert await balance_of(sessionmaker, BOHDAN) == 5


async def test_duel_tie_keeps_money(env, monkeypatch, sessionmaker):
    bot, say, _ = env
    challenge, accept, _ = await start_duel(bot, say, 5)
    monkeypatch.setattr(games_service, "duel_rolls", lambda: [(1, 1), (2, 2), (3, 3)])
    await bot.press(BOHDAN, as_message(challenge), accept)
    assert "при своїх" in edits(bot)[-1]
    assert [await balance_of(sessionmaker, u) for u in (ANNA, BOHDAN)] == [10, 10]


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


async def test_duel_result_is_sent_when_editing_fails(env, monkeypatch, sessionmaker):
    from aiogram.exceptions import TelegramRetryAfter

    bot, say, _ = env
    challenge, accept, _ = await start_duel(bot, say, 4)
    monkeypatch.setattr(games_service, "duel_rolls", lambda: [(1, 6)])
    original = type(bot).__call__

    async def flaky(self, method, request_timeout=None):
        if isinstance(method, EditMessageText):
            raise TelegramRetryAfter(method=method, message="Too Many Requests", retry_after=10)
        return await original(self, method, request_timeout)

    monkeypatch.setattr(type(bot), "__call__", flaky)
    await bot.press(BOHDAN, as_message(challenge), accept)
    assert isinstance(bot.calls[-1], SendMessage) and "перемагає" in bot.calls[-1].text
    assert [await balance_of(sessionmaker, u) for u in (ANNA, BOHDAN)] == [6, 14]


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
