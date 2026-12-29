from datetime import UTC, date, datetime, timedelta

import pytest
from aiogram.methods import EditMessageText

from bot.config import BankConfig, EconomyConfig, LotteryConfig, ReputationConfig, TitleTier
from bot.db.models import Loan, Member
from bot.db.state import set_state
from bot.handlers import bank as handlers
from bot.handlers import games as games_handlers
from bot.jobs import rewards
from bot.services import bank, blackjack, community, games, roulette, shop
from bot.services.community import EconomyError
from bot.services.titles import loan_limit
from tests.test_community import CHAT as CHAT_ID
from tests.test_community import post
from tests.test_dispatch import ANNA, BOHDAN, CHAT, as_sent, balance_of, env, env_app  # noqa: F401  (fixture)
from tests.test_roulette import button, last_sent

CFG, ECO = BankConfig(max_share=1), EconomyConfig()
REP = ReputationConfig(titles=[TitleTier(min=0, title="x", loan=1000)])  # limits have their own test


def test_debt_is_rounded_up():
    assert [bank.debt_for(a, CFG) for a in (1, 5, 11, 35, 50)] == [2, 6, 14, 42, 60]
    assert bank.collect_from(50, 60, CFG) == 70
    for balance in (0, 10, 37):  # a loan of this size is not collected at once, a smaller one would be
        least = bank.smallest_loan(balance, CFG)
        assert balance + least < bank.collect_from(least, bank.debt_for(least, CFG), CFG)
        if least > 1:
            assert balance + least - 1 >= bank.collect_from(least - 1, bank.debt_for(least - 1, CFG), CFG)


async def test_loan_life(sessionmaker):
    async with sessionmaker() as s:
        await post(s, 1)
        with pytest.raises(EconomyError, match="У банку 0"):
            await bank.borrow(s, CHAT_ID, 1, 50, CFG, ECO, REP)
        await bank.deposit(s, CHAT_ID, 40)
        await bank.deposit(s, CHAT_ID, 30)
        with pytest.raises(EconomyError, match="від 26"):  # the balance is 10
            await bank.borrow(s, CHAT_ID, 1, 20, CFG, ECO, REP)
        loan, member = await bank.borrow(s, CHAT_ID, 1, 50, CFG, ECO, REP)
        assert (loan.debt, member.balance, await bank.balance(s, CHAT_ID)) == (60, 60, 20)
        with pytest.raises(EconomyError, match="поверни борг"):
            await bank.ensure_no_debt(s, CHAT_ID, 1, ECO)

        await community.change_balance(s, CHAT_ID, 1, 9, "test", start_balance=10)  # 69: one short of 60 + 10
        assert await bank.collect(s, CHAT_ID, CFG, ECO) == []
        await community.change_balance(s, CHAT_ID, 1, 1, "test", start_balance=10)
        ((paid, loan, member),) = await bank.collect(s, CHAT_ID, CFG, ECO)
        assert (paid, member.balance, await bank.balance(s, CHAT_ID)) == (60, 10, 80) and loan.repaid_at
        assert await bank.collect(s, CHAT_ID, CFG, ECO) == []
        await bank.ensure_no_debt(s, CHAT_ID, 1, ECO)

        await bank.borrow(s, CHAT_ID, 1, 50, CFG, ECO, REP)  # by hand: the debt itself is enough
        paid, loan, member = await bank.repay(s, CHAT_ID, 1, 20, ECO)
        assert (paid, loan.debt, member.balance, await bank.balance(s, CHAT_ID)) == (20, 40, 40, 50)
        assert loan.repaid_at is None
        await community.change_balance(s, CHAT_ID, 1, 7, "test", start_balance=10)  # 47: one short of 40 + 8
        assert await bank.collect(s, CHAT_ID, CFG, ECO) == []
        await community.change_balance(s, CHAT_ID, 1, -17, "test", start_balance=10)
        with pytest.raises(EconomyError, match="/repay 30"):  # the whole debt is too much
            await bank.repay(s, CHAT_ID, 1, None, ECO)
        await community.change_balance(s, CHAT_ID, 1, 10, "test", start_balance=10)
        paid, loan, member = await bank.repay(s, CHAT_ID, 1, 100, ECO)  # never more than the debt
        assert paid == 40 and loan.repaid_at
        assert (member.balance, await bank.balance(s, CHAT_ID)) == (0, 90)
        with pytest.raises(EconomyError, match="нічого не винен"):
            await bank.repay(s, CHAT_ID, 1, None, ECO)


async def test_losses_and_fees_go_to_the_bank(sessionmaker, monkeypatch):
    from bot.config import BlackjackConfig, RouletteConfig

    now, day = datetime.now(UTC), date(2026, 12, 18)
    async with sessionmaker() as s:
        for uid in (1, 2):
            await post(s, uid)
            (await s.get(Member, (CHAT_ID, uid))).balance = 1000

        async def grown(before=[0]):  # noqa: B006
            total = await bank.balance(s, CHAT_ID)
            delta, before[0] = total - before[0], total
            return delta

        rnd = await roulette.open_round(s, CHAT_ID, 1, now, RouletteConfig())
        for uid, spots, amount in ((1, ["red", "black"], 10), (2, ["red"], 7)):
            await roulette.place_bets(s, rnd, uid, spots, amount, now, RouletteConfig(), ECO)
        monkeypatch.setattr(roulette, "spin", lambda: 17)  # black: the first player is at zero, the second loses
        await roulette.settle(s, rnd, ECO)
        assert await grown() == 7

        rnd = await blackjack.open_round(s, CHAT_ID, 1, now, BlackjackConfig())
        for uid, amount in ((1, 10), (2, 20)):
            await blackjack.place_bet(s, rnd, uid, amount, now, BlackjackConfig(), ECO)
        monkeypatch.setattr(blackjack, "new_deck", lambda: "TSTH" + "TD7C" + "TC8D")  # 20, 17, dealer 18
        await blackjack.deal(s, rnd, now, BlackjackConfig())
        await blackjack.settle(s, rnd, ECO)
        assert await grown() == 10  # the bank keeps the difference: 20 lost, 10 won

        for uid in (1, 2):
            await games.buy_tickets(s, CHAT_ID, uid, day, 5, LotteryConfig(ticket_price=2), ECO)
        await games.draw_lottery(s, CHAT_ID, day, LotteryConfig(ticket_price=2, fee=0.1), ECO)
        assert await grown() == 2

        item = await shop.add_item(s, CHAT_ID, "Пиво", 30, None, 1)
        await shop.buy(s, CHAT_ID, 1, item.id, ECO)
        assert await grown() == 30


async def test_slot_and_duel_feed_the_bank(env, sessionmaker, monkeypatch):  # noqa: F811
    bot, say, _ = env

    async def in_bank():
        async with sessionmaker() as s:
            return await bank.balance(s, CHAT.id)

    monkeypatch.setattr(games, "slot_spin", lambda: 2)  # the command itself spins once: a pair
    await say(ANNA, "/slot 5")
    msg = as_sent(bot, last_sent(bot))
    for value, expected in ((64, 0), (2, 0), (7, 5)):  # a jackpot, a pair (bet back), a miss
        monkeypatch.setattr(games, "slot_spin", lambda value=value: value)
        for panel in games_handlers.SLOTS.values():
            panel.last_spin = 0
        call = next(c for c in reversed(bot.calls) if getattr(c, "reply_markup", None))
        await bot.press(ANNA, msg, button(call, "Крутити"))
        assert await in_bank() == expected, value

    await say(BOHDAN, "привіт")
    monkeypatch.setattr(games, "duel_rolls", lambda: [(6, 1)])
    await say(ANNA, "/duel @bohdan 10")
    call = next(c for c in reversed(bot.calls) if getattr(c, "reply_markup", None))
    assert "2 іде в банк" in call.text
    await bot.press(BOHDAN, as_sent(bot, call), button(call, "Прийняти"))
    assert await in_bank() == 7 and any("у банк 2" in t for t in bot.texts())


async def test_bank_panel_and_collection(env, sessionmaker):  # noqa: F811
    bot, say, _ = env
    handlers._asked.clear()
    async with sessionmaker() as s:
        await bank.deposit(s, CHAT.id, 100)
        await s.commit()
    await say(BOHDAN, "привіт")
    await say(ANNA, "привіт")
    async with sessionmaker() as s:
        (await s.get(Member, (CHAT.id, ANNA.id))).reputation = 20
        await s.commit()
    await say(ANNA, "/bank")
    call = last_sent(bot)
    msg = as_sent(bot, call)
    assert "100 калетів" in call.text and "Боржники" not in call.text
    assert [b.text for b in call.reply_markup.inline_keyboard[0]] == ["💸 10", "💸 25", "💸 50"]  # no 100

    await bot.press(ANNA, msg, button(call, "💸 50"))
    assert "Повернути доведеться 60" in bot.calls[-1].text and await balance_of(sessionmaker, ANNA) == 10
    await bot.press(ANNA, msg, button(call, "💸 50"))
    assert await balance_of(sessionmaker, ANNA) == 60
    refreshed = bot.calls[-1]
    assert isinstance(refreshed, EditMessageText) and "Аня — 60 (50 + 10 відсотків), до " in refreshed.text
    assert "50 калетів" in refreshed.text

    await say(ANNA, "/pay @bohdan 5")
    assert "Спершу поверни борг" in bot.texts()[-1]
    await say(ANNA, "/balance")
    assert "Борг банку: 60 (50 + 10 відсотків)" in bot.texts()[-1]
    await say(ANNA, "/stats")
    assert "Борг банку: <b>60 (50 + 10 відсотків)</b>" in bot.texts()[-1]

    count = len(bot.calls)
    await handlers.collect_debts(env_app(bot))
    assert len(bot.calls) == count  # not enough yet, silence
    async with sessionmaker() as s:
        (await s.get(Member, (CHAT.id, ANNA.id))).balance = 75
        await s.commit()
    await handlers.collect_debts(env_app(bot))
    assert "Аня повертає банку <b>60 калетів" in bot.texts()[-1] and await balance_of(sessionmaker, ANNA) == 15

    async with sessionmaker() as s:
        (await s.get(Member, (CHAT.id, BOHDAN.id))).reputation = -1
        await s.commit()
    await say(BOHDAN, "/loan 50")
    assert "опущений" in bot.texts()[-1]
    await say(ANNA, "/loan 50")
    assert "Позика 50" in bot.texts()[-1]
    await say(ANNA, "/repay")
    assert (
        "Повернуто 60" in bot.texts()[-1]
        and "позика 50 + 10 відсотків" in bot.texts()[-1]
        and await balance_of(sessionmaker, ANNA) == 5
    )


async def test_bank_pays_the_winnings(sessionmaker):
    async with sessionmaker() as s:
        await bank.deposit(s, CHAT_ID, 30)
        assert await bank.settle_game(s, CHAT_ID, 20) == -20 and await bank.balance(s, CHAT_ID) == 10
        assert await bank.settle_game(s, CHAT_ID, 25) == -10 and await bank.balance(s, CHAT_ID) == 0
        assert await bank.settle_game(s, CHAT_ID, 5) == 0
        assert await bank.settle_game(s, CHAT_ID, -8) == 8 and await bank.balance(s, CHAT_ID) == 8
        assert await bank.settle_game(s, CHAT_ID + 1, 5) == 0  # a chat without a bank yet
    assert bank.game_line(-8, 8) == "🏦 У банк: 8" and bank.game_line(20, -20) == "🏦 З банку: 20"
    assert bank.game_line(25, -10) == "🏦 З банку: 10, у касі бракувало, ще 15 додала гра"
    assert bank.game_line(5, 0) == "🏦 Каса порожня, 5 додала гра" and bank.game_line(0, 0) == ""


async def test_loan_limits(sessionmaker):
    cfg, rep = BankConfig(), ReputationConfig()
    assert [loan_limit(r, rep) for r in (-1, 0, 5, 6, 20, 151, 999)] == [0, 10, 25, 40, 100, 300, 300]
    own = ReputationConfig(titles=[{"min": 5, "title": "b"}, {"min": 0, "title": "a", "loan": 7}])
    assert loan_limit(9, own) == 7  # a title without a limit takes the one below
    async with sessionmaker() as s:
        await post(s, 1)
        member = await s.get(Member, (CHAT_ID, 1))
        member.balance, member.reputation = 0, 5
        await bank.deposit(s, CHAT_ID, 40)
        with pytest.raises(EconomyError, match="«каловічок» — до 25"):
            await bank.borrow(s, CHAT_ID, 1, 26, cfg, ECO, rep)
        with pytest.raises(EconomyError, match="до 20"):  # half of the bank
            await bank.borrow(s, CHAT_ID, 1, 21, cfg, ECO, rep)
        member.balance = 10  # needs at least 26, but the limit is 25: no contradicting advice
        with pytest.raises(EconomyError, match="ще не потрібна"):
            await bank.borrow(s, CHAT_ID, 1, 20, cfg, ECO, rep)
        member.balance = 0
        await bank.borrow(s, CHAT_ID, 1, 20, cfg, ECO, rep)
        with pytest.raises(EconomyError, match="зараз до 0"):  # half of the bank in parts is still a half
            await bank.borrow(s, CHAT_ID, 1, 1, cfg, ECO, rep)


async def test_loan_in_parts(sessionmaker):
    cfg, rep = BankConfig(), ReputationConfig()
    async with sessionmaker() as s:
        await post(s, 1)
        member = await s.get(Member, (CHAT_ID, 1))
        member.balance, member.reputation = 0, 0  # the limit is 10
        await bank.deposit(s, CHAT_ID, 1000)
        for i in range(1, 11):
            loan, member = await bank.borrow(s, CHAT_ID, 1, 1, cfg, ECO, rep)
            assert (loan.amount, bank.principal(loan, cfg)) == (i, i)
        assert (loan.debt, member.balance) == (12, 10)  # as one loan of 10
        assert len(await bank.active_loans(s, CHAT_ID)) == 1
        with pytest.raises(EconomyError, match="уже взято 10. Поверни"):
            await bank.borrow(s, CHAT_ID, 1, 1, cfg, ECO, rep)

        await bank.repay(s, CHAT_ID, 1, 4, ECO)
        with pytest.raises(EconomyError, match="добрати ще 4"):
            await bank.borrow(s, CHAT_ID, 1, 5, cfg, ECO, rep)
        loan, member = await bank.borrow(s, CHAT_ID, 1, 4, cfg, ECO, rep)
        assert bank.split_debt(loan, cfg) == "13 (10 + 3 відсотки)" and member.balance == 10  # 20% of all the 14 taken

        member.reputation = 1  # a higher title: 15 more
        loan, member = await bank.borrow(s, CHAT_ID, 1, 15, cfg, ECO, rep)
        assert bank.principal(loan, cfg) == 25
        await bank.repay(s, CHAT_ID, 1, 20, ECO)
        loan.taken_at = datetime.now(UTC) - timedelta(days=9)
        await s.flush()
        with pytest.raises(EconomyError, match="прострочено"):
            await bank.borrow(s, CHAT_ID, 1, 1, cfg, ECO, rep)


async def test_deposit_interest(sessionmaker):
    async with sessionmaker() as s:
        await post(s, 1)
        (await s.get(Member, (CHAT_ID, 1))).balance = 200
        with pytest.raises(EconomyError, match="Недостатньо"):
            await bank.save(s, CHAT_ID, 1, 201, CFG, ECO)
        savings, member = await bank.save(s, CHAT_ID, 1, 100, CFG, ECO)
        assert (savings.amount, member.balance, await bank.balance(s, CHAT_ID)) == (100, 100, 100)  # in the till
        with pytest.raises(EconomyError, match="на депозиті"):  # no loan next to savings
            await bank.borrow(s, CHAT_ID, 1, 1, CFG, ECO, REP)

        assert await bank.pay_interest(s, CHAT_ID, CFG) == 0 and savings.accrued == 0  # the first night: too fresh
        for _ in range(7):
            await bank.pay_interest(s, CHAT_ID, CFG)
        assert savings.earned == savings.amount - 100 == 15
        assert await bank.balance(s, CHAT_ID) == 100  # only the promise grows

        with pytest.raises(EconomyError, match="лише 115"):
            await bank.withdraw(s, CHAT_ID, 1, 116, ECO)
        asked, paid, savings, member = await bank.withdraw(s, CHAT_ID, 1, 40, ECO)
        assert (asked, paid, savings.amount, savings.bearing, member.balance) == (40, 40, 75, 75, 140)
        assert [(m.user_id, saved) for m, saved in await bank.richest(s, CHAT_ID, 5)] == [(1, 75)]


async def test_bank_short_of_money(sessionmaker):
    async with sessionmaker() as s:
        for uid in (1, 2, 3):
            await post(s, uid)
            (await s.get(Member, (CHAT_ID, uid))).balance = 70
        for uid in (1, 2):
            await bank.save(s, CHAT_ID, uid, 70, CFG, ECO)
        assert await bank.settle_game(s, CHAT_ID, 120) == -120  # somebody is very lucky: 20 are left

        asked, paid, savings, member = await bank.withdraw(s, CHAT_ID, 1, None, ECO)
        assert (asked, paid, savings.amount, savings.pending, member.balance) == (70, 20, 0, 50, 20)
        with pytest.raises(EconomyError, match="вже в черзі"):
            await bank.withdraw(s, CHAT_ID, 1, None, ECO)
        with pytest.raises(EconomyError, match="дочекайся виплати"):
            await bank.save(s, CHAT_ID, 1, 5, CFG, ECO)
        with pytest.raises(EconomyError, match="скрутному"):
            await bank.borrow(s, CHAT_ID, 3, 200, CFG, ECO, REP)

        await bank.deposit(s, CHAT_ID, 30)
        asked, paid, *_ = await bank.withdraw(s, CHAT_ID, 2, 10, ECO)
        assert (asked, paid) == (10, 0)  # not ahead of those who wait
        assert await bank.pay_queue(s, CHAT_ID, ECO) == []  # the first one gets 30 of 50
        assert (await bank.savings_of(s, CHAT_ID, 1)).pending == 20
        await bank.deposit(s, CHAT_ID, 35)
        assert [m.user_id for m in await bank.pay_queue(s, CHAT_ID, ECO)] == [1, 2]
        assert (await s.get(Member, (CHAT_ID, 1))).balance == 70 and await bank.balance(s, CHAT_ID) == 5
        assert not await bank.waiting(s, CHAT_ID) and await bank.pay_queue(s, CHAT_ID, ECO) == []


async def test_queue_in_the_chat(env, sessionmaker):  # noqa: F811
    bot, say, _ = env
    app = env_app(bot)
    await say(ANNA, "/deposit 10")
    async with sessionmaker() as s:
        await bank.settle_game(s, CHAT.id, 7)
        await s.commit()
    await say(ANNA, "/withdraw")
    assert "скрутному становищі. Видано 3 з 10" in bot.texts()[-1] and "(7)" in bot.texts()[-1]
    await say(ANNA, "/balance")
    assert "На депозиті: 7" in bot.texts()[-1]
    await say(ANNA, "/box")
    assert "скрутному" in bot.texts()[-1]
    await say(ANNA, "/bank")
    call = last_sent(bot)
    assert "Черга на виплату" in call.text and "1. Аня — 7" in call.text
    assert not any("💸" in b.text for row in call.reply_markup.inline_keyboard for b in row)
    async with sessionmaker() as s:
        await bank.deposit(s, CHAT.id, 9)
        await s.commit()
    await handlers.collect_debts(app)
    assert "банк нарешті повернув увесь депозит" in bot.texts()[-1] and await balance_of(sessionmaker, ANNA) == 10
    count = len(bot.calls)
    await handlers.collect_debts(app)
    assert len(bot.calls) == count


async def test_bank_grows_with_the_group(env, sessionmaker):  # noqa: F811
    bot, say, _ = env
    app = env_app(bot)
    today = datetime.now(app.config.tz).date()

    async def in_bank():
        async with sessionmaker() as s:
            return await bank.balance(s, CHAT.id)

    for user in (ANNA, BOHDAN):
        await say(user, "привіт")
    app.config.bank.min_capital = 5
    for _ in range(2):  # once, whatever happens
        await handlers.open_banks(app)
        assert await in_bank() == 20
    async with sessionmaker() as s:
        await bank.settle_game(s, CHAT.id, 20)
        await s.commit()
    for _ in range(2):  # each day once
        await rewards.settle_banks(app, today)
        assert await in_bank() == 2
    async with sessionmaker() as s:
        await bank.deposit(s, CHAT.id, 500)
        await bank.support(s, CHAT.id, today, app.config.bank)
        assert await bank.balance(s, CHAT.id) == 502  # a rich bank gets nothing


async def test_overdue_loan_costs_reputation(env, sessionmaker):  # noqa: F811
    bot, say, _ = env
    app = env_app(bot)
    today = datetime.now(app.config.tz).date()
    for user in (ANNA, BOHDAN):
        await say(user, "привіт")
    now = datetime.now(UTC)
    async with sessionmaker() as s:
        for user, days, rep in ((ANNA, 8, 20), (BOHDAN, 7, 20)):  # Bohdan still has the last day
            s.add(Loan(chat_id=CHAT.id, user_id=user.id, amount=50, debt=60, taken_at=now - timedelta(days=days)))
            (await s.get(Member, (CHAT.id, user.id))).reputation = rep
        await s.commit()
    await rewards.pay_daily_rewards(app, today)
    assert "Прострочили борг банку: Аня ⭐️ -2" in bot.texts()[-1]
    async with sessionmaker() as s:
        anna = await s.get(Member, (CHAT.id, ANNA.id))
        reputations = {anna.reputation, (await s.get(Member, (CHAT.id, BOHDAN.id))).reputation}
        assert reputations == {20 + 10 - 2, 20 + 5}
        anna.reputation = 1
        (change,) = await bank.punish_overdue(s, CHAT.id, today, app.config.bank, ECO, app.config.tz)
        assert (change.delta, anna.reputation) == (-1, 0)  # never into the restricted title
        assert not await bank.punish_overdue(s, CHAT.id, today, app.config.bank, ECO, app.config.tz)
        await s.rollback()
    await say(ANNA, "/bank")
    assert "прострочено з" in last_sent(bot).text
    await say(ANNA, "/deposit 5")
    assert "Спершу поверни борг" in bot.texts()[-1]


async def test_terms_are_a_page_of_the_panel(env):  # noqa: F811
    bot, say, _ = env
    await say(ANNA, "/bank")
    call = last_sent(bot)
    msg = as_sent(bot, call)
    assert "У касі" in call.text and "комісі" not in call.text and "/loan" not in call.text
    await bot.press(ANNA, msg, button(call, "Умови банку"))
    page = bot.calls[-1]
    assert page.message_id == msg.message_id and "20%" in page.text and "+15%" in page.text and "/loan 30" in page.text
    await bot.press(ANNA, msg, button(page, "Банк"))
    assert bot.calls[-1].text == call.text


async def test_deposit_buttons(env, sessionmaker):  # noqa: F811
    bot, say, _ = env
    await say(ANNA, "/bank")
    call = last_sent(bot)
    msg = as_sent(bot, call)
    await bot.press(ANNA, msg, button(call, "📥 10"))
    assert "Сума вкладів: <b>10</b>" in bot.calls[-1].text and await balance_of(sessionmaker, ANNA) == 0
    assert "Вкладники</b>\n• Аня — 10" in bot.calls[-1].text
    await say(ANNA, "/balance")
    assert "На депозиті: 10" in bot.texts()[-1]
    await say(ANNA, "/rich")
    assert "Аня — 10 (депозит 10)" in bot.texts()[-1]
    await bot.press(ANNA, msg, button(call, "Мій рахунок"))
    assert "Депозит: 10" in bot.calls[-1].text and "Кредитний ліміт: 10, взято 0" in bot.calls[-1].text
    await say(ANNA, "/withdraw усе")
    assert "Формат" in bot.texts()[-1]
    await say(ANNA, "/withdraw 4")
    assert "на депозиті 6" in bot.texts()[-1]
    await bot.press(ANNA, msg, button(call, "Зняти депозит"))
    assert await balance_of(sessionmaker, ANNA) == 10


async def test_repay_in_parts(env, sessionmaker):  # noqa: F811
    bot, say, _ = env
    handlers._asked_repay.clear()
    await say(ANNA, "привіт")
    async with sessionmaker() as s:
        s.add(Loan(chat_id=CHAT.id, user_id=ANNA.id, amount=50, debt=60))
        (await s.get(Member, (CHAT.id, ANNA.id))).balance = 40
        await s.commit()
    await say(ANNA, "/repay трохи")
    assert "Формат" in bot.texts()[-1]
    await say(ANNA, "/repay 15")
    assert "Повернуто 15" in bot.texts()[-1] and "лишилося 45" in bot.texts()[-1]
    await say(ANNA, "/bank")
    call = last_sent(bot)
    msg = as_sent(bot, call)
    assert "Аня — 45 (35 + 10 відсотків), до" in call.text and "Вкладники" not in call.text
    await say(BOHDAN, "/rich")
    assert "Аня — 25 (борг банку 45)" in bot.texts()[-1]
    await bot.press(ANNA, msg, button(call, "Повернути борг"))
    assert "віддати всі 25" in bot.calls[-1].text and await balance_of(sessionmaker, ANNA) == 25
    await bot.press(ANNA, msg, button(call, "Повернути борг"))
    assert await balance_of(sessionmaker, ANNA) == 0 and "Аня — 20 (10 + 10 відсотків), до" in bot.calls[-1].text
    async with sessionmaker() as s:
        (await s.get(Member, (CHAT.id, ANNA.id))).balance = 22
        await s.commit()
    await bot.press(ANNA, msg, button(call, "Повернути борг"))  # enough: one tap
    assert await balance_of(sessionmaker, ANNA) == 2 and "Боржники" not in bot.calls[-1].text


async def test_debtors_are_reminded(env, sessionmaker):  # noqa: F811
    bot, say, _ = env
    app = env_app(bot)
    for user in (ANNA, BOHDAN):
        await say(user, "привіт")
    await handlers.remind_debtors(app, 0)
    assert not bot.calls  # nobody owes anything
    now = datetime.now(UTC)
    async with sessionmaker() as s:
        s.add(Loan(chat_id=CHAT.id, user_id=ANNA.id, amount=50, debt=60, taken_at=now - timedelta(days=9)))
        s.add(Loan(chat_id=CHAT.id, user_id=BOHDAN.id, amount=5, debt=6, taken_at=now))
        await s.commit()
    await handlers.remind_debtors(app, 0)
    await handlers.remind_debtors(app, 1)
    first, second = bot.texts()
    assert first.splitlines()[2] != second.splitlines()[2]  # different texts on the same day
    assert (
        "Аня</a> — <b>60 (50 + 10 відсотків)</b>, ⏰ <b>прострочено</b>" in first
        and "6 (5 + 1 відсоток)</b>, сплатити" in first
    )
    call = last_sent(bot)
    await bot.press(BOHDAN, as_sent(bot, call), button(call, "Погасити"))
    assert await balance_of(sessionmaker, BOHDAN) == 4


async def test_levy(env, sessionmaker):  # noqa: F811
    bot, say, _ = env
    app = env_app(bot)
    tz, now = app.config.tz, datetime.now(app.config.tz)
    noon = now.replace(hour=12, minute=0, second=0, microsecond=0)
    for _ in range(100):
        assert 9 <= handlers._levy_moment(noon.replace(hour=0), app).hour < 23
        assert handlers._levy_moment(noon, app) >= noon  # never in the past
    assert handlers._levy_moment(noon.replace(hour=23, minute=30), app) is None

    for user in (ANNA, BOHDAN):
        await say(user, "привіт")
    async with sessionmaker() as s:
        for user, days, balance, debt in ((ANNA, 2, 41, 60), (BOHDAN, 9, 40, 8)):
            s.add(Loan(chat_id=CHAT.id, user_id=user.id, amount=50, debt=debt, taken_at=now - timedelta(days=days)))
            (await s.get(Member, (CHAT.id, user.id))).balance = balance
        await s.commit()
    count = len(bot.calls)
    await handlers.levy_tick(app)  # only chooses the moment
    assert len(bot.calls) == count and await balance_of(sessionmaker, ANNA) == 41
    async with sessionmaker() as s:
        await set_state(s, f"levy:{CHAT.id}", {"day": now.date().isoformat(), "at": (now - timedelta(1)).isoformat()})
        await s.commit()
    for _ in range(2):  # once a day
        await handlers.levy_tick(app)
        assert await balance_of(sessionmaker, ANNA) == 36  # 10% of 41, rounded up
        assert await balance_of(sessionmaker, BOHDAN) == 32  # 25% is 10, but the debt is only 8
        assert len(bot.calls) == count + 1
    assert "Аня −5, лишилося 55 (45 + 10 відсотків)" in bot.texts()[-1] and "Богдан −8, борг закрито" in bot.texts()[-1]

    async with sessionmaker() as s:
        assert await bank.balance(s, CHAT.id) == 13
        (await s.get(Member, (CHAT.id, ANNA.id))).balance = 0
        assert await bank.levy(s, CHAT.id, now.date(), app.config.bank, ECO, tz) == []  # nothing to take
        (await s.get(Member, (CHAT.id, ANNA.id))).balance = 50
        assert await bank.levy(s, CHAT.id, now.date() - timedelta(days=2), app.config.bank, ECO, tz) == []  # just taken


async def test_more_with_a_button(env, sessionmaker):  # noqa: F811
    bot, say, _ = env
    async with sessionmaker() as s:
        await bank.deposit(s, CHAT.id, 1000)
        await s.commit()
    await say(ANNA, "привіт")
    async with sessionmaker() as s:
        member = await s.get(Member, (CHAT.id, ANNA.id))
        member.balance, member.reputation = 0, 6  # the limit is 40
        await s.commit()
    await say(ANNA, "/loan 10")
    await say(ANNA, "/loan 5")
    assert "Повернути 18 (15 + 3 відсотки)" in bot.texts()[-1]
    await say(ANNA, "/bank")
    call = last_sent(bot)
    msg = as_sent(bot, call)
    await bot.press(ANNA, msg, button(call, "💸 25"))
    assert "Добрати 25? Борг стане 48, строк той самий" in bot.calls[-1].text
    await bot.press(ANNA, msg, button(call, "💸 25"))
    assert "Аня — 48 (40 + 8 відсотків)" in bot.calls[-1].text and await balance_of(sessionmaker, ANNA) == 40
    await bot.press(ANNA, msg, button(call, "Мій рахунок"))
    assert "Кредитний ліміт: 40, взято 40" in bot.calls[-1].text
    await say(ANNA, "/titles")
    assert "<b>проходимець</b> · позика до 40" in bot.texts()[-1]
