import random
from datetime import UTC, datetime, time, timedelta
from zoneinfo import ZoneInfo

import pytest
from aiogram.methods import SetMessageReaction
from sqlalchemy import select

from bot.config import WheelConfig
from bot.db.models import Member, WheelGame
from bot.services import wheel
from tests.test_dispatch import (
    ANNA,
    BOHDAN,
    CHAT,
    env,  # noqa: F401  (fixture)
)

TZ = ZoneInfo("Europe/Kyiv")
CFG = WheelConfig(reveal_minutes=20, reward_per_letter=2)


def at(h, m=0, day=21):
    return datetime(2026, 12, day, h, m, tzinfo=TZ)


def test_builtin_words():
    words = wheel.builtin_words()
    usable = [w for w in words if CFG.min_length <= len(w) <= CFG.max_length]
    assert len(usable) > 700
    assert all(wheel.LETTERS_RE.match(w) for w in words)
    assert words["береза"] == "🌳 рослина"


def test_next_reveal_skips_night():
    assert wheel.next_reveal(at(12), CFG) == at(12, 20)
    assert wheel.next_reveal(at(23), CFG) == at(23, 20)  # the last word of the day gets its letters
    assert wheel.next_reveal(at(23, 40), CFG) == at(9, day=22)  # 00:00 is quiet
    assert wheel.next_reveal(at(23, 39), CFG) == at(23, 59)
    late = WheelConfig(quiet_from=time(23))  # quiet hours across midnight
    assert wheel.next_reveal(at(22, 50), late) == at(9, day=22)
    assert wheel.in_quiet(time(23, 30), late) and not wheel.in_quiet(time(23, 30), CFG)
    assert wheel.in_quiet(time(3), CFG) and not wheel.in_quiet(time(9), CFG)


def test_board_and_matching():
    g = WheelGame(word="береза", revealed=[0, 3])
    assert wheel.board(g) == "Б _ _ Е _ _"
    assert wheel.hidden(g) == 4 and wheel.prize(g, CFG) == 8
    assert wheel.matches_board("берега", g)  # fits the open letters
    assert not wheel.matches_board("привіт", g)
    assert not wheel.matches_board("берези", WheelGame(word="береза", revealed=[5]))
    assert wheel.attempts_limit(g, CFG) == 6
    assert wheel.attempts_limit(g, WheelConfig(max_attempts=0)) == 0


async def test_game_flow_service(sessionmaker):
    rng = random.Random(5)
    async with sessionmaker() as s:
        game, old = await wheel.start(s, CHAT.id, at(9), CFG, rng)
        assert old is None and len(game.revealed) == 1 and CFG.min_length <= len(game.word) <= CFG.max_length
        steps = 0
        while not await wheel.reveal(s, game, at(9, 30), CFG, rng):
            steps += 1
        assert steps == len(game.word) - 2 and game.finished and game.winner_id is None
        second, old = await wheel.start(s, CHAT.id, at(12), CFG, rng)
        third, old = await wheel.start(s, CHAT.id, at(15), CFG, rng)
        assert old.id == second.id and old.finished  # unfinished word closed by the next one
        assert len({game.word, second.word, third.word}) == 3  # words don't repeat


async def test_guess_flow(env, sessionmaker):  # noqa: F811
    from bot.handlers.wheel import reveal_due, start_rounds
    from tests.test_dispatch import env_app

    bot, say, _ = env
    app = env_app(bot)
    await say(ANNA, "привіт")
    await say(BOHDAN, "привіт")
    await start_rounds(app)
    assert "Поле чудес" in bot.texts()[-1]
    async with sessionmaker() as s:
        game = (await s.scalars(select(WheelGame))).one()
        game.word, game.revealed = "береза", [0]  # make the test deterministic
        await s.commit()

    # wrong guesses that fit the board get 👎; Bohdan has 6 attempts
    for _ in range(5):
        await say(BOHDAN, "берега")
    assert isinstance(bot.calls[-1], SetMessageReaction)
    await say(BOHDAN, "берега")
    assert "остання спроба" in bot.texts()[-1]
    calls = len(bot.calls)
    await say(BOHDAN, "береза")  # out of attempts: ignored even if right
    await say(ANNA, "привіт")  # normal talk is not a guess
    assert len(bot.calls) == calls

    # a letter opens
    async with sessionmaker() as s:
        g = await s.get(WheelGame, game.id)
        g.next_reveal_at = datetime.now(UTC) - timedelta(seconds=1)
        await s.commit()
    await reveal_due(app)
    async with sessionmaker() as s:
        g = await s.get(WheelGame, game.id)
        opened = len(g.revealed)
    if not wheel.in_quiet(datetime.now(TZ).time(), app.config.wheel):
        assert "Відкрилась буква <b>" in bot.texts()[-2]
        assert opened == 2 and "Поле чудес" in bot.texts()[-2]  # new board, then the old one is deleted
        assert type(bot.calls[-1]).__name__ == "DeleteMessage"

    await say(ANNA, "Береза!")
    win = bot.texts()[-1]
    prize = 6 - opened  # 1 per hidden letter
    assert "Аня" in win and "БЕРЕЗА" in win and f"+{prize} кале" in win
    async with sessionmaker() as s:
        assert (await s.get(Member, (CHAT.id, ANNA.id))).balance == 10 + prize
        assert (await s.get(WheelGame, game.id)).winner_id == ANNA.id
    calls = len(bot.calls)
    await say(BOHDAN, "береза")
    assert len(bot.calls) == calls  # game over


async def test_buried_board_moves_down(env, sessionmaker, monkeypatch):  # noqa: F811
    from bot.handlers.wheel import bump_boards, start_rounds
    from tests.test_dispatch import env_app

    bot, say, _ = env
    app = env_app(bot)
    monkeypatch.setattr(app.config.wheel, "bump_messages", 3)
    await start_rounds(app)
    async with sessionmaker() as s:
        game = (await s.scalars(select(WheelGame))).one()
        game.message_id = 1  # the fake chat numbers members' messages from 1
        await s.commit()
    for text in ("раз", "два", "три"):
        await say(ANNA, text)  # ids 1..3: two of them are below the board
    calls = len(bot.calls)
    await bump_boards(app)
    assert len(bot.calls) == calls
    await say(ANNA, "чотири")
    await bump_boards(app)
    assert "Поле чудес" in bot.texts()[-2] and "Відкрилась" not in bot.texts()[-2]
    assert bot.calls[-1].message_id == 1  # the old board is deleted
    calls = len(bot.calls)
    await bump_boards(app)
    assert len(bot.calls) == calls


@pytest.mark.parametrize("word", ["шаурма", "ГОЛУБЦІ"])
async def test_addword(env, sessionmaker, word):  # noqa: F811
    from bot.db.models import CustomWord

    bot, say, _ = env
    await say(ANNA, f"/addword {word} 🍲 їжа")  # Anna is an admin in the test settings
    assert "Додано" in bot.texts()[-1]
    await say(BOHDAN, "/addword пиріг")  # not an admin
    async with sessionmaker() as s:
        assert [w.word for w in await s.scalars(select(CustomWord))] == [word.lower()]


async def test_guessed_words_are_counted(env, sessionmaker):  # noqa: F811
    bot, say, _ = env
    await say(ANNA, "/top слова")
    assert "ще ніхто" in bot.texts()[-1]
    await say(ANNA, "привіт")
    await say(BOHDAN, "привіт")
    async with sessionmaker() as s:
        rows = [(BOHDAN.id, CHAT.id)] * 2 + [(ANNA.id, CHAT.id), (None, CHAT.id), (ANNA.id, -5), (ANNA.id, -5)]
        for i, (winner, chat) in enumerate(rows):
            s.add(WheelGame(chat_id=chat, word="береза", category="x", revealed=[0], winner_id=winner, finished=True,
                            next_reveal_at=at(9), finished_at=at(10, i)))  # fmt: skip
        await s.commit()
    await say(ANNA, "топ слів")
    assert "🥇 Богдан — 2 слова\n🥈 Аня — 1 слово 👈" in bot.texts()[-1]
    await say(ANNA, "/stats")
    assert "Вгадано слів: <b>1</b> (#2)" in bot.texts()[-1]


async def test_a_win_shows_how_many_words(env, sessionmaker):  # noqa: F811
    bot, say, _ = env
    await say(ANNA, "привіт")
    for n in (1, 2):
        async with sessionmaker() as s:
            s.add(WheelGame(chat_id=CHAT.id, word="береза", category="x", revealed=[0], next_reveal_at=at(9)))
            await s.commit()
        await say(ANNA, "береза")
        assert f"Вгадано слів: <b>{n}</b> (#1)" in bot.texts()[-1]


async def test_all_local_words_play(sessionmaker):
    from bot.services.wheel_words import WORDS

    async with sessionmaker() as s:
        pool = await wheel.word_pool(s, CFG)
    local = {w for w, category in pool.items() if "локальне" in category}
    assert local == {w.lower() for w in WORDS["local"].split()}
    assert all(CFG.min_length <= len(w) <= CFG.max_length for w in pool.keys() - local)
