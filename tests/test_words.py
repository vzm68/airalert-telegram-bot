import pytest

from bot.db.models import DailyStat, WheelGame
from bot.services import blackjack, roulette, wheel
from tests.test_dispatch import ANNA, BOHDAN, CHAT, env, env_app  # noqa: F401  (fixture)


@pytest.mark.parametrize(
    "text, answer",
    [
        ("Баланс", "У тебе"),
        ("рейтинг", "Репутацію"),
        ("ТОП чату", "Рейтинг активності за весь час"),
        ("топ дня", "Рейтинг активності за сьогодні"),
        ("багаті", "Найбагатші"),
        ("статистика", "Повідомлення:"),
        ("стата", "Повідомлення:"),
        ("рулетка", "Рулетка"),
        (" 21 ", "Блекджек"),
        ("слот", "ставка"),
        ("банк", "Банк чату"),
        ("Кто дня?", "титулів ще немає"),
    ],
)
async def test_word_is_a_command(env, text, answer):  # noqa: F811
    bot, say, _ = env
    await say(ANNA, "привіт усім")
    await say(ANNA, text)
    assert any(answer in t for t in bot.texts()), bot.texts()


async def test_only_the_word_alone(env, sessionmaker):  # noqa: F811
    bot, say, _ = env
    await say(ANNA, "привіт усім")
    for text in ("топ", "ну і топ", "мій баланс", "топ!", "мені 21", "банк закритий"):
        await say(ANNA, text)
    assert not bot.calls
    await say(ANNA, "банк")
    async with sessionmaker() as s:  # talk is counted, the command word is not
        assert (await s.scalar(DailyStat.__table__.select().with_only_columns(DailyStat.messages))) == 7
        assert await roulette.active_round(s, CHAT.id) is None and await blackjack.active_round(s, CHAT.id) is None


async def test_wheel_word_is_a_guess(env, sessionmaker):  # noqa: F811
    from datetime import UTC, datetime, timedelta

    bot, say, _ = env
    await say(ANNA, "привіт усім")
    async with sessionmaker() as s:
        s.add(
            WheelGame(
                chat_id=CHAT.id, word="рулетка", category="🎲", revealed=[0],
                next_reveal_at=datetime.now(UTC) + timedelta(hours=1),
            )
        )  # fmt: skip
        await s.commit()
    await say(BOHDAN, "рулетка")
    assert "вгадує слово" in bot.texts()[-1]
    async with sessionmaker() as s:
        assert await wheel.active(s, CHAT.id) is None and await roulette.active_round(s, CHAT.id) is None


async def test_kto_dnya(env):  # noqa: F811
    bot, say, _ = env
    await say(ANNA, "привіт усім")
    await say(ANNA, "Кто лох дня?")
    assert "Лох дня" in bot.texts()[-1]
    await say(ANNA, "хто лох дня")  # the same title in both languages
    assert "вже визначено" in bot.texts()[-1]
