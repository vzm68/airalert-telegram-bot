from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace

import pytest
from aiogram.types import ReactionTypeEmoji
from aiogram.types import User as TgUser

from bot.config import AppConfig, EconomyConfig, ReputationConfig
from bot.db.models import DailyStat, Member, Transaction
from bot.handlers.reactions import reaction_value
from bot.jobs.rewards import pay_daily_rewards
from bot.services import community
from bot.services.community import EconomyError, plural
from tests.conftest import FakeNotifier

CHAT = -100500
DAY = date(2026, 12, 18)
ECO = EconomyConfig()


def tg(uid: int, first: str = "User", username: str | None = None) -> TgUser:
    return TgUser(id=uid, is_bot=False, first_name=first, username=username)


async def post(session, uid, n=1, day=DAY, start_msg=0, count=True, name="User"):
    for i in range(n):
        await community.record_message(
            session, chat_id=CHAT, user=tg(uid, name, f"user{uid}"), message_id=uid * 1000 + start_msg + i,
            sent_at=datetime(2026, 12, 18, 10, 0, tzinfo=UTC) + timedelta(seconds=i), day=day,
            count=count, start_balance=ECO.start_balance,
        )  # fmt: skip


def test_plural():
    forms = ECO.currency
    assert [plural(n, forms) for n in (1, 2, 5, 11, 21, 22, 25, 112)] == [
        "калет", "калети", "калетів", "калетів", "калет", "калети", "калетів", "калетів",
    ]  # fmt: skip


async def test_stats_periods_and_start_balance(sessionmaker):
    async with sessionmaker() as s:
        await post(s, 1, 3)
        await post(s, 1, 2, day=DAY - timedelta(days=3), start_msg=100)
        await post(s, 1, 4, day=DAY - timedelta(days=20), start_msg=200)
        await post(s, 1, 1, day=DAY - timedelta(days=90), start_msg=300)
        await post(s, 1, 1, start_msg=400, count=False)  # a command: author stored, not counted
        await post(s, 2, 5, start_msg=0)
        await s.commit()
        st = await community.member_stats(s, CHAT, 1, DAY)
        assert (st.messages.today, st.messages.week, st.messages.month, st.messages.total) == (3, 5, 9, 10)
        assert st.member.balance == 10 and st.rank_total == 1 and st.rank_today == 2
        starts = (await s.scalars(Transaction.__table__.select().where(Transaction.reason == "start"))).all()
        assert len(starts) == 2  # once per member, not per message
        chat = await community.chat_stats(s, CHAT, DAY)
        assert chat.messages.today == 8 and chat.active_today == 2 and chat.members == 2


async def test_top_tie_breaks_by_who_was_first(sessionmaker):
    async with sessionmaker() as s:
        await post(s, 1, 2)
        await post(s, 2, 2)
        await post(s, 3, 5)
        await s.commit()
        top = await community.top_messages(s, CHAT, DAY, 10, until=DAY)
        assert [(u.id, n) for u, n in top] == [(3, 5), (1, 2), (2, 2)]


async def test_transfer(sessionmaker):
    async with sessionmaker() as s:
        await post(s, 1)
        await post(s, 2)
        a, b = await community.transfer(s, CHAT, 1, 2, 7, ECO)
        assert (a.balance, b.balance) == (3, 17)
        with pytest.raises(EconomyError):
            await community.transfer(s, CHAT, 1, 2, 4, ECO)
        with pytest.raises(EconomyError):
            await community.transfer(s, CHAT, 1, 1, 1, ECO)
        with pytest.raises(EconomyError):
            await community.transfer(s, CHAT, 1, 2, 0, ECO)


async def test_votes(sessionmaker):
    day_start = datetime(2026, 12, 18, tzinfo=UTC)

    async def vote(s, voter, msg, value, limit=0):
        return await community.apply_vote(
            s, chat_id=CHAT, message_id=msg, voter_id=voter, value=value,
            day_start=day_start, daily_limit=limit, start_balance=10,
        )  # fmt: skip

    async with sessionmaker() as s:
        await post(s, 1, 3)  # messages 1000..1002 by user 1
        assert await vote(s, 1, 1000, 1) is None  # self-vote ignored
        assert (await vote(s, 2, 1000, 1)).reputation == 1
        assert await vote(s, 2, 1000, 1) is None  # same reaction again
        assert (await vote(s, 2, 1000, -1)).reputation == -1  # 👍 -> 👎 = -2
        assert (await vote(s, 2, 1000, 0)).reputation == 0  # removed
        assert await vote(s, 2, 99999, 1) is None  # unknown message
        # daily limit: 1 vote per day
        assert (await vote(s, 3, 1001, 1, limit=1)).reputation == 1
        assert await vote(s, 3, 1002, 1, limit=1) is None
        await s.commit()
        assert (await s.get(Member, (CHAT, 1))).reputation == 1


def test_reaction_value():
    cfg = ReputationConfig()
    assert reaction_value([ReactionTypeEmoji(emoji="❤")], cfg) == 1
    assert reaction_value([ReactionTypeEmoji(emoji="❤️")], cfg) == 1
    assert reaction_value([ReactionTypeEmoji(emoji="👎")], cfg) == -1
    assert reaction_value([ReactionTypeEmoji(emoji="🤔")], cfg) == 0
    assert reaction_value([], cfg) == 0


def rewards_app(sessionmaker, sent, left=()):
    async def send_message(chat_id, text, **_):
        sent.append((chat_id, text))

    async def get_chat_member(chat_id, user_id):
        return SimpleNamespace(status="left" if user_id in left else "member")

    return SimpleNamespace(
        config=AppConfig(), sessionmaker=sessionmaker, notifier=FakeNotifier(),
        settings=SimpleNamespace(chats=[CHAT, 42]),
        bot=SimpleNamespace(send_message=send_message, get_chat_member=get_chat_member),
    )  # fmt: skip


async def members(sessionmaker, field, *ids):
    async with sessionmaker() as s:
        return {uid: getattr(await s.get(Member, (CHAT, uid)), field) for uid in ids}


async def test_daily_rewards_once(sessionmaker):
    async with sessionmaker() as s:
        await post(s, 1, 9, name="Аня")
        await post(s, 2, 5, name="Богдан")
        await post(s, 3, 3, name="Віра")
        await post(s, 4, 1, name="Гліб")
        await s.commit()

    sent = []
    app = rewards_app(sessionmaker, sent)
    await pay_daily_rewards(app, DAY)
    await pay_daily_rewards(app, DAY)  # second run must not pay again
    assert await members(sessionmaker, "balance", 1, 2, 3, 4) == {1: 20, 2: 15, 3: 13, 4: 11}
    assert await members(sessionmaker, "reputation", 1, 2, 3, 4) == {1: 10, 2: 5, 3: 3, 4: 1}
    assert len(sent) == 1
    text = sent[0][1]
    assert "Аня — 9 · <b>+10 калетів 💩</b> · ⭐️ +10" in text
    assert "Інші, хто писав (1): <b>+1 калет 💩</b> · ⭐️ +1" in text and "🚫" not in text
    assert "Аня: забродівший → <b>проходимець</b>" in text and "Мовчали" not in text


async def test_silence_penalty_grows_and_resets(sessionmaker):
    async with sessionmaker() as s:
        for uid, name in ((1, "Аня"), (2, "Богдан"), (3, "Віра")):
            await post(s, uid, 1, name=name)
            member = await s.get(Member, (CHAT, uid))
            member.joined_at = datetime(2020, 1, 1, tzinfo=UTC)
            member.reputation = 10
        await s.commit()
    sent = []
    app = rewards_app(sessionmaker, sent, left={3})

    async def settle(offset, *writers):
        day = DAY + timedelta(days=offset)
        async with sessionmaker() as s:
            s.add_all(DailyStat(chat_id=CHAT, user_id=u, day=day, messages=1) for u in writers)
            await s.commit()
        await pay_daily_rewards(app, day)
        return (await members(sessionmaker, "reputation", 2))[2]

    assert await settle(1, 1) == 9
    assert await settle(2, 1) == 7
    assert await settle(3) == 7 and len(sent) == 2  # nobody wrote at all: the bot was off, no penalty
    assert await settle(4, 1) == 4
    assert await settle(5, 1) == 0
    assert await settle(6, 1) == -5
    assert "Мовчали: Богдан -5" in sent[-1][1] and "🚫 Богдан: забродівший → <b>опущений</b>" in sent[-1][1]
    assert await settle(7, 1) == -10  # the sixth day in a row: capped at 5
    assert await settle(8, 1, 2) == -9  # restricted members still earn +1 for writing, without a place
    assert (await members(sessionmaker, "balance", 2))[2] == 10
    assert await settle(9, 1) == -10  # the count starts over
    assert (await members(sessionmaker, "reputation", 3))[3] == 10  # left the group


async def test_newcomers_are_not_punished(sessionmaker):
    async with sessionmaker() as s:
        await post(s, 1, 1, name="Аня")
        await community.touch_user(s, TgUser(id=2, is_bot=False, first_name="Новенький"))
        m = await community.ensure_member(s, CHAT, 2, 10)
        m.joined_at = datetime.combine(DAY, datetime.min.time(), tzinfo=UTC) + timedelta(hours=12)
        await s.commit()
    await pay_daily_rewards(rewards_app(sessionmaker, []), DAY)
    assert (await members(sessionmaker, "reputation", 2))[2] == 0


def test_gifs_are_counted_but_not_stickers():
    from aiogram.types import Animation, Chat, Document, Message, Sticker

    from bot.middlewares.stats import is_counted

    base = {"message_id": 1, "date": datetime.now(UTC), "chat": Chat(id=CHAT, type="supergroup")}
    sticker = Sticker(file_id="s", file_unique_id="s", type="regular", width=1, height=1, is_animated=False,
                      is_video=False)  # fmt: skip
    gif = Animation(file_id="g", file_unique_id="g", width=1, height=1, duration=1)
    assert is_counted(Message(**base, text="привіт"))
    assert not is_counted(Message(**base, text="/stats"))
    assert not is_counted(Message(**base, sticker=sticker))
    # Telegram sends GIFs with both `animation` and `document`
    assert is_counted(Message(**base, animation=gif, document=Document(file_id="g", file_unique_id="g")))
    assert is_counted(Message(**base, animation=gif))


def test_spam_guard():
    from aiogram.types import Animation, Chat, Message

    from bot.config import AntispamConfig
    from bot.services.spam import SpamGuard

    guard, cfg, start = SpamGuard(), AntispamConfig(), datetime(2026, 1, 1, tzinfo=UTC)
    gif = Animation(file_id="g", file_unique_id="g", width=1, height=1, duration=1)

    def send(second, uid=1, **content):
        msg = Message(message_id=1, date=start + timedelta(seconds=second), chat=Chat(id=CHAT, type="supergroup"),
                      from_user=tg(uid), **content)  # fmt: skip
        return guard.check(msg, cfg)

    counted, spam, ignored = (True, False), (False, True), (False, False)
    assert all(send(i, uid=2, text=f"нормальне повідомлення {i}") == counted for i in range(20))
    assert all(send(i * 15, uid=3, animation=gif) == counted for i in range(20))  # GIFs at a calm pace
    # GIFs and tiny texts add up; the sixth within a minute is too much
    assert [send(i, animation=gif) for i in range(3)] == [counted] * 3
    assert [send(3, text="ок"), send(4, text="АААааа"), send(5, text="ха")] == [counted, counted, spam]
    assert send(6, animation=gif) == ignored  # warned only once
    assert send(300, text="звичайне довге повідомлення") == ignored
    assert send(300, uid=2, text="ок") == counted  # others are not affected
    assert send(606, animation=gif) == counted  # 10 minutes later


def test_emoji_only_messages_are_not_counted():
    from datetime import UTC, datetime

    from aiogram.types import Chat, Dice, Message
    from aiogram.types import User as TgUser

    from bot.middlewares.stats import is_counted

    base = dict(message_id=1, date=datetime.now(UTC), chat=Chat(id=-1, type="supergroup"),
                from_user=TgUser(id=1, is_bot=False, first_name="A"))  # fmt: skip
    for text in ("😂😂😂", "🔥 !!!", "👍🏻", "1️⃣2️⃣3️⃣", "❤️‍🔥", "...", "  "):
        assert not is_counted(Message(**base, text=text)), text
    for text in ("ок 😂", "😂 lol", "5", "так"):
        assert is_counted(Message(**base, text=text)), text
    assert not is_counted(Message(**base, dice=Dice(emoji="🎲", value=3)))


async def test_boosting_one_member_is_paused(sessionmaker):
    from sqlalchemy import update

    from bot.db.models import ReputationVote

    now = datetime.now(UTC)

    async with sessionmaker() as s:
        await post(s, 1, n=8)  # messages 1000..1007
        await post(s, 3)  # 3000

        async def vote(message_id, voter=2, value=1):
            return await community.apply_vote(
                s, chat_id=CHAT, message_id=message_id, voter_id=voter, value=value, start_balance=10,
                day_start=now - timedelta(hours=1), daily_limit=20, burst_votes=4, burst_minutes=5,
            )  # fmt: skip

        assert all([await vote(m) for m in range(1000, 1004)])
        assert await vote(1004) is None and (await s.get(Member, (CHAT, 1))).reputation == 4
        assert await vote(1004, value=0) is None  # taking an ignored reaction back changes nothing
        assert await vote(3000) and await vote(1004, voter=3)  # other people are not affected
        assert (await vote(1000, value=-1)).delta == -2  # changing one's mind is always possible

        await s.execute(update(ReputationVote).values(created_at=now - timedelta(minutes=6)))
        assert await vote(1005)  # the pause is over
