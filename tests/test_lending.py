from datetime import timedelta

import pytest
from sqlalchemy import select, update

from bot.config import BankConfig
from bot.db.models import Loan, Member, MemberLoan
from bot.services import bank, lending
from tests.test_dispatch import ANNA, BOHDAN, CHAT, as_sent, balance_of, env  # noqa: F401  (fixture)
from tests.test_roulette import button, last_sent


async def set_member(sessionmaker, user, **values):
    async with sessionmaker() as s:
        await s.execute(update(Member).where(Member.user_id == user.id).values(**values))
        await s.commit()


@pytest.fixture
async def chat(env, sessionmaker):  # noqa: F811
    bot, say, _ = env
    for user in (ANNA, BOHDAN):
        await say(user, "привіт")
    await set_member(sessionmaker, BOHDAN, balance=100)
    return bot, say


async def ask(bot, say, text="/borrow @bohdan 30"):
    await say(ANNA, text)
    call = last_sent(bot)
    return as_sent(bot, call), call


def test_interest_is_shown():
    cfg = BankConfig()
    shown = [bank.split_debt(Loan(amount=100, debt=d), cfg) for d in (120, 50, 20, 3)]
    assert shown == ["120 (100 + 20 відсотків)", "50 (30 + 20 відсотків)", "20 (лише відсотки)", "3 (лише відсотки)"]


async def test_borrow_and_pay_back(chat, sessionmaker):
    bot, say = chat
    msg, call = await ask(bot, say, "/borrow bohdan 30")  # the @ may be forgotten
    assert "просить позичити <b>30" in call.text and "Уже винен" not in call.text
    yes = button(call, "Позичити")
    await bot.press(ANNA, msg, yes)  # not hers to agree
    assert "Відповісти може лише" in bot.calls[-1].text and await balance_of(sessionmaker, ANNA) == 10
    await bot.press(BOHDAN, msg, yes)
    assert "Богдан позичає Аня <b>30" in bot.calls[-1].text
    await bot.press(BOHDAN, msg, yes)  # a double tap
    assert "неактуальний" in bot.calls[-1].text
    assert (await balance_of(sessionmaker, ANNA), await balance_of(sessionmaker, BOHDAN)) == (40, 70)

    await say(ANNA, "/balance")
    assert "Борг учасникам: <b>30</b> (Богдан 30)" in bot.texts()[-1]
    await say(BOHDAN, "/stats")
    assert "Позичено іншим: <b>30</b> (Аня 30)" in bot.texts()[-1]
    await say(ANNA, "/rich")
    assert "Аня — 40 (борг учасникам 30)" in bot.texts()[-1]
    await say(BOHDAN, "/borrow @anna 5")
    assert "і так винен(на) тобі 30" in bot.texts()[-1]

    msg, call = await ask(bot, say, "/borrow @bohdan 10")  # one more on top
    assert "Уже винен(на): учасникам 30" in call.text
    await bot.press(BOHDAN, msg, button(call, "Позичити"))
    assert "разом борг 40" in bot.calls[-1].text

    await say(ANNA, "/pay @bohdan 35")
    assert "У рахунок боргу: 35, лишилося 5" in bot.texts()[-1]
    await say(ANNA, "/pay @bohdan 8")  # 3 of them are a present
    assert "У рахунок боргу: 5, борг закрито" in bot.texts()[-1]
    await say(ANNA, "/pay @bohdan 1")
    assert "боргу" not in bot.texts()[-1]
    assert (await balance_of(sessionmaker, ANNA), await balance_of(sessionmaker, BOHDAN)) == (6, 104)
    async with sessionmaker() as s:
        assert all(x.repaid_at for x in await s.scalars(select(MemberLoan)))


async def test_refuse_cancel_expire(chat, sessionmaker):
    bot, say = chat
    msg, call = await ask(bot, say)
    await bot.press(BOHDAN, msg, button(call, "Відхилити"))
    assert "Богдан не позичає Аня" in bot.calls[-1].text
    msg, call = await ask(bot, say)
    await bot.press(ANNA, msg, button(call, "Відхилити"))
    assert "більше не просить" in bot.calls[-1].text

    msg, call = await ask(bot, say)
    await set_member(sessionmaker, BOHDAN, balance=5)  # spent it in the meantime
    await bot.press(BOHDAN, msg, button(call, "Позичити"))
    assert "має лише 5" in bot.calls[-1].text
    await set_member(sessionmaker, BOHDAN, balance=100)
    async with sessionmaker() as s:
        loan = await s.scalar(select(MemberLoan))
        loan.created_at -= timedelta(hours=25)
        await s.commit()
    await bot.press(BOHDAN, msg, button(call, "Позичити"))
    assert "неактуальний" in bot.calls[-1].text and await balance_of(sessionmaker, ANNA) == 10

    for text, answer in (
        ("/borrow 30", "Позичити в учасника"),
        ("/borrow @anna 5", "собі й так довіряєш"),
        ("/borrow @bohdan 101", "має лише 100"),
        ("/borrow @bohdan 0", "більшою за нуль"),
    ):
        await say(ANNA, text)
        assert answer in bot.texts()[-1]
    await set_member(sessionmaker, ANNA, reputation=-1)
    await say(ANNA, "/borrow @bohdan 5")
    assert "опущений" in bot.texts()[-1]


async def test_with_a_debt_to_the_bank(chat, sessionmaker):
    bot, say = chat
    msg, call = await ask(bot, say)
    await bot.press(BOHDAN, msg, button(call, "Позичити"))
    async with sessionmaker() as s:
        s.add(Loan(chat_id=CHAT.id, user_id=ANNA.id, amount=50, debt=60))
        await s.commit()
    await say(ANNA, "/pay @bohdan 31")  # above the debt it would be a present from the bank's kalets
    assert "лише те, що винен(на): 30" in bot.texts()[-1]
    await say(ANNA, "/pay @bohdan 30")
    assert "борг закрито" in bot.texts()[-1]
    await say(ANNA, "/pay @bohdan 1")
    assert "Спершу поверни борг банку" in bot.texts()[-1]
    await say(BOHDAN, "/borrow @anna 1")
    assert "має борг банку" in bot.texts()[-1]
    async with sessionmaker() as s:
        assert await lending.total_debts(s, CHAT.id) == {}
