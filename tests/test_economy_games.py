import random
from datetime import UTC, date, datetime, timedelta

import pytest

from bot.config import EconomyConfig, LotteryConfig, SlotConfig
from bot.db.models import Member
from bot.services import games, giveaway, shop
from bot.services.community import EconomyError
from bot.services.giveaway import GiveawayError
from tests.test_community import CHAT, post

ECO = EconomyConfig()
DAY = date(2026, 12, 18)


def test_slot_decoding_matches_telegram():
    assert games.slot_reels(1) == [0, 0, 0]  # bar bar bar
    assert games.slot_reels(22) == [1, 1, 1]  # grapes
    assert games.slot_reels(43) == [2, 2, 2]  # lemons
    assert games.slot_reels(64) == [3, 3, 3]  # 777
    with pytest.raises(ValueError):
        games.slot_reels(0)


def test_slot_return_to_player_is_below_100_percent():
    cfg = SlotConfig()
    rtp = sum(games.slot_multiplier(v, cfg)[0] for v in range(1, 65)) / 64
    assert 0.85 < rtp < 1.0
    assert games.slot_multiplier(64, cfg) == (cfg.jackpot, "ДЖЕКПОТ")


def test_duel_payout():
    assert games.duel_payout(10, 0.1) == (18, 2)
    assert games.duel_payout(1, 0.1) == (2, 0)


async def test_shop_buy_and_stock(sessionmaker):
    async with sessionmaker() as s:
        await post(s, 1)
        item = await shop.add_item(s, CHAT, "Пиво", 4, 2, created_by=1)
        p, m = await shop.buy(s, CHAT, 1, item.id, ECO)
        assert (p.price, m.balance, item.stock) == (4, 6, 1)
        await shop.buy(s, CHAT, 1, item.id, ECO)
        assert item.active is False  # sold out
        with pytest.raises(EconomyError):
            await shop.buy(s, CHAT, 1, item.id, ECO)
        expensive = await shop.add_item(s, CHAT, "Яхта", 1000, None, created_by=1)
        with pytest.raises(EconomyError):
            await shop.buy(s, CHAT, 1, expensive.id, ECO)
        assert [i.title for i in await shop.list_items(s, CHAT)] == ["Яхта"]


async def test_lottery_buy_and_draw(sessionmaker):
    cfg = LotteryConfig(ticket_price=2, max_tickets_per_day=4, fee=0.1)
    async with sessionmaker() as s:
        await post(s, 1)
        await post(s, 2)
        assert await games.buy_tickets(s, CHAT, 1, DAY, 3, cfg, ECO) == 3
        await games.buy_tickets(s, CHAT, 2, DAY, 2, cfg, ECO)
        with pytest.raises(EconomyError):
            await games.buy_tickets(s, CHAT, 1, DAY, 2, cfg, ECO)  # over the daily max
        state = await games.lottery_state(s, CHAT, DAY, cfg)
        assert (state.pot, state.tickets, state.players) == (10, 5, 2)
        result = await games.draw_lottery(s, CHAT, DAY, cfg, ECO, rng=random.Random(1))
        assert (result.prize, result.burned) == (9, 1)
        balances = {u: (await s.get(Member, (CHAT, u))).balance for u in (1, 2)}
        assert sum(balances.values()) == 20 - 10 + 9  # start 10+10, tickets -10, prize +9
        assert await games.draw_lottery(s, CHAT, DAY + timedelta(days=1), cfg, ECO) is None


async def test_lottery_with_one_player_is_refunded(sessionmaker):
    cfg = LotteryConfig(ticket_price=2, fee=0.1)
    async with sessionmaker() as s:
        await post(s, 1)
        await games.buy_tickets(s, CHAT, 1, DAY, 3, cfg, ECO)
        result = await games.draw_lottery(s, CHAT, DAY, cfg, ECO)
        assert result.refunded and (result.prize, result.burned) == (6, 0)
        assert (await s.get(Member, (CHAT, 1))).balance == 10


def test_weighted_pick_is_fair_enough():
    rng = random.Random(42)
    wins = [games.pick_weighted([(1, 1), (2, 3)], rng) for _ in range(4000)]
    assert 0.7 < wins.count(2) / len(wins) < 0.8


def test_giveaway_args():
    assert giveaway.parse_args("Розіграш сюрстремінгу", 30, 7) == (30, 1, "Розіграш сюрстремінгу")
    assert giveaway.parse_args("2h x3 Пиво", 30, 7) == (120, 3, "Пиво")
    assert giveaway.parse_args("х2 15хв Кава", 30, 7) == (15, 2, "Кава")
    assert giveaway.parse_args("1d Торт", 30, 7) == (1440, 1, "Торт")
    for bad in ("", "2h", "30d Довго", "x50 Багато"):
        with pytest.raises(GiveawayError):
            giveaway.parse_args(bad, 30, 7)


async def test_giveaway_lifecycle(sessionmaker):
    now = datetime(2026, 12, 18, 10, 0, tzinfo=UTC)
    async with sessionmaker() as s:
        for uid in (1, 2, 3):
            await post(s, uid)
        g = await giveaway.create(s, CHAT, 1, "Сюрстремінг", 30, 2, now)
        assert await giveaway.toggle_entry(s, g.id, 2) is True
        assert await giveaway.toggle_entry(s, g.id, 3) is True
        assert await giveaway.toggle_entry(s, g.id, 3) is False  # pressed again: left
        assert await giveaway.toggle_entry(s, g.id, 3) is True
        await s.flush()
        assert await giveaway.due(s, now + timedelta(minutes=29)) == []
        assert [x.id for x in await giveaway.due(s, now + timedelta(minutes=30))] == [g.id]
        winners = await giveaway.finish(s, g, rng=random.Random(0))
        assert sorted(w.id for w in winners) == [2, 3]  # 2 winners out of 2 participants
        assert await giveaway.toggle_entry(s, g.id, 1) is None  # finished


def test_bet_ladder_and_rolls():
    cfg = SlotConfig(min_bet=2, max_bet=30)
    assert games.next_bet(7, 1, cfg) == 10 and games.next_bet(7, -1, cfg) == 5
    assert games.next_bet(20, 1, cfg) == 30 and games.next_bet(30, 1, cfg) == 30
    assert games.next_bet(2, -1, cfg) == 2
    assert {games.slot_spin() for _ in range(5000)} == set(range(1, 65))
    for _ in range(200):
        rounds = games.duel_rolls()
        assert 1 <= len(rounds) <= games.DUEL_ROUNDS
        assert all(a == b for a, b in rounds[:-1])
