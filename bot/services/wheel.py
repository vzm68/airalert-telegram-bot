"""«Поле чудес»: a word appears with one letter open, a new letter opens every N minutes,
the first member who writes the word gets `reward_per_letter` for every letter that was still hidden."""

from __future__ import annotations

import re
import secrets
from dataclasses import dataclass
from datetime import UTC, datetime, time, timedelta
from enum import Enum

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from bot.config import WheelConfig
from bot.db.models import CustomWord, MessageAuthor, User, WheelAttempt, WheelGame
from bot.services.wheel_words import CATEGORIES, WORDS

LETTERS_RE = re.compile(r"^[а-щьюяґєії]+$")
GUESS_RE = re.compile(r"^\s*([А-ЩЬЮЯҐЄІЇа-щьюяґєії]{3,32})\s*[!.?]*\s*$")


LOCAL = "local"  # the group's own words: all of them play, whatever their length


def normalize(text: str) -> str:
    return text.strip().strip("!.?").lower()


def builtin_words() -> dict[str, str]:
    """word -> category hint ("🌳 рослина"). The first category a word appears in wins, but local ones go before all."""
    out: dict[str, str] = {}
    for key, text in sorted(WORDS.items(), key=lambda item: item[0] != LOCAL):
        emoji, name = CATEGORIES[key]
        for raw in text.split():
            word = raw.lower()
            if LETTERS_RE.match(word):
                out.setdefault(word, f"{emoji} {name}")
    return out


_BUILTIN = builtin_words()
_LOCAL = " ".join(CATEGORIES[LOCAL])


async def word_pool(session: AsyncSession, cfg: WheelConfig) -> dict[str, str]:
    pool = {w: c for w, c in _BUILTIN.items() if c == _LOCAL or cfg.min_length <= len(w) <= cfg.max_length}
    for cw in await session.scalars(select(CustomWord)):
        pool[cw.word] = cw.category  # custom words are used whatever their length
    return pool


async def pick_word(session: AsyncSession, chat_id: int, cfg: WheelConfig, rng) -> tuple[str, str]:
    pool = await word_pool(session, cfg)
    if not pool:
        raise RuntimeError("No words for «Поле чудес»")
    used = list(
        await session.scalars(select(WheelGame.word).where(WheelGame.chat_id == chat_id).order_by(WheelGame.id.desc()))
    )
    fresh = [w for w in pool if w not in set(used)]
    if not fresh:  # everything was used: avoid the most recent half
        recent = set(used[: len(pool) // 2])
        fresh = [w for w in pool if w not in recent] or list(pool)
    word = rng.choice(sorted(fresh))
    return word, pool[word]


# ------------------------------------------------------------------ time


def in_quiet(t: time, cfg: WheelConfig) -> bool:
    if cfg.quiet_from == cfg.quiet_to:
        return False
    if cfg.quiet_from < cfg.quiet_to:
        return cfg.quiet_from <= t < cfg.quiet_to
    return t >= cfg.quiet_from or t < cfg.quiet_to


def quiet_end(local: datetime, cfg: WheelConfig) -> datetime:
    end = datetime.combine(local.date(), cfg.quiet_to, local.tzinfo)
    return end if end > local else end + timedelta(days=1)


def next_reveal(after: datetime, cfg: WheelConfig) -> datetime:
    """`after` is local; returns the local time of the next letter, skipping the quiet hours."""
    when = after + timedelta(minutes=cfg.reveal_minutes)
    return quiet_end(when, cfg) if in_quiet(when.time(), cfg) else when


# ------------------------------------------------------------------ board


def hidden(game: WheelGame) -> int:
    return len(game.word) - len(set(game.revealed))


def prize(game: WheelGame, cfg: WheelConfig) -> int:
    return hidden(game) * cfg.reward_per_letter


def board(game: WheelGame, reveal_all: bool = False) -> str:
    opened = set(game.revealed)
    return " ".join(ch.upper() if reveal_all or i in opened else "_" for i, ch in enumerate(game.word))


def attempts_limit(game: WheelGame, cfg: WheelConfig) -> int:
    """0 = unlimited."""
    return len(game.word) if cfg.max_attempts is None else cfg.max_attempts


def matches_board(guess: str, game: WheelGame) -> bool:
    """A message is treated as a guess only if it fits the open letters (so normal talk isn't one)."""
    return len(guess) == len(game.word) and all(guess[i] == game.word[i] for i in game.revealed)


def _open_one(game: WheelGame, rng) -> None:
    closed = [i for i in range(len(game.word)) if i not in set(game.revealed)]
    if closed:
        game.revealed = [*game.revealed, rng.choice(closed)]  # reassign: JSON column change tracking


# ------------------------------------------------------------------ game flow


async def active(session: AsyncSession, chat_id: int) -> WheelGame | None:
    return await session.scalar(
        select(WheelGame)
        .where(WheelGame.chat_id == chat_id, WheelGame.finished.is_(False))
        .order_by(WheelGame.id.desc())
    )


async def start(
    session: AsyncSession, chat_id: int, now: datetime, cfg: WheelConfig, rng=None
) -> tuple[WheelGame, WheelGame | None]:
    """New word; an unfinished previous one is closed without a winner. `now` is local."""
    rng = rng or secrets.SystemRandom()
    old = await active(session, chat_id)
    if old:
        old.finished, old.finished_at = True, datetime.now(UTC)
    word, category = await pick_word(session, chat_id, cfg, rng)
    game = WheelGame(chat_id=chat_id, word=word, category=category, revealed=[],
                     next_reveal_at=next_reveal(now, cfg).astimezone(UTC))  # fmt: skip
    _open_one(game, rng)
    session.add(game)
    await session.flush()
    return game, old


async def buried(session: AsyncSession, limit: int) -> list[WheelGame]:
    """Active games whose board has at least `limit` members' messages below it."""
    below = (
        select(func.count())
        .select_from(MessageAuthor)
        .where(MessageAuthor.chat_id == WheelGame.chat_id, MessageAuthor.message_id > WheelGame.message_id)
        .scalar_subquery()
    )
    return list((await session.scalars(select(WheelGame).where(WheelGame.finished.is_(False), below >= limit))).all())


async def due(session: AsyncSession, now: datetime) -> list[WheelGame]:
    rows = await session.scalars(
        select(WheelGame).where(WheelGame.finished.is_(False), WheelGame.next_reveal_at <= now.astimezone(UTC))
    )
    return list(rows.all())


async def reveal(session: AsyncSession, game: WheelGame, now: datetime, cfg: WheelConfig, rng=None) -> bool:
    """Open one more letter (now is local). Returns True if the word got fully opened (game over)."""
    _open_one(game, rng or secrets.SystemRandom())
    if hidden(game) == 0:
        game.finished, game.finished_at = True, datetime.now(UTC)
        return True
    game.next_reveal_at = next_reveal(now, cfg).astimezone(UTC)
    return False


class Outcome(Enum):
    IGNORED = "ignored"  # not a guess for this board, or no attempts left
    WRONG = "wrong"
    LAST_WRONG = "last_wrong"  # wrong, and that was the last attempt
    WIN = "win"


@dataclass(slots=True)
class GuessResult:
    outcome: Outcome
    reward: int = 0
    attempts_left: int | None = None


async def guess(session: AsyncSession, game: WheelGame, user_id: int, text: str, cfg: WheelConfig) -> GuessResult:
    word = normalize(text)
    if game.finished or not matches_board(word, game):
        return GuessResult(Outcome.IGNORED)
    attempt = await session.get(WheelAttempt, (game.id, user_id))
    limit = attempts_limit(game, cfg)
    if limit and attempt and attempt.attempts >= limit:
        return GuessResult(Outcome.IGNORED)
    if word == game.word:
        reward = prize(game, cfg)
        # atomic: if two people write the word at the same moment, only the first wins
        won = await session.execute(
            update(WheelGame)
            .where(WheelGame.id == game.id, WheelGame.finished.is_(False))
            .values(finished=True, winner_id=user_id, reward=reward, finished_at=datetime.now(UTC))
        )
        if won.rowcount != 1:
            return GuessResult(Outcome.IGNORED)
        game.finished, game.winner_id, game.reward = True, user_id, reward
        return GuessResult(Outcome.WIN, reward)
    if attempt is None:
        attempt = WheelAttempt(game_id=game.id, user_id=user_id, attempts=0)
        session.add(attempt)
    attempt.attempts += 1
    if not limit:
        return GuessResult(Outcome.WRONG)
    left = limit - attempt.attempts
    return GuessResult(Outcome.LAST_WRONG if left <= 0 else Outcome.WRONG, attempts_left=left)


async def top_guessers(session: AsyncSession, chat_id: int) -> list[tuple[User, int]]:
    """Everybody who has guessed a word, with the number of words. Ties: whoever reached it earlier is higher."""
    words = func.count(WheelGame.id)
    rows = await session.execute(
        select(User, words)
        .join(WheelGame, WheelGame.winner_id == User.id)
        .where(WheelGame.chat_id == chat_id)
        .group_by(User.id)
        .order_by(words.desc(), func.max(WheelGame.finished_at))
    )
    return [(u, n) for u, n in rows.all()]


async def guessed(session: AsyncSession, chat_id: int, user_id: int) -> tuple[int, int | None]:
    """(how many words the member has guessed, place in the rating or None)."""
    for place, (user, n) in enumerate(await top_guessers(session, chat_id), 1):
        if user.id == user_id:
            return n, place
    return 0, None


async def add_word(session: AsyncSession, word: str, category: str, added_by: int) -> CustomWord:
    word = normalize(word)
    if not LETTERS_RE.match(word) or not 3 <= len(word) <= 20:
        raise ValueError("Слово має складатися лише з українських букв (3–20), без апострофа й дефіса")
    cw = await session.get(CustomWord, word)
    if cw:
        cw.category = category
    else:
        cw = CustomWord(word=word, category=category, added_by=added_by)
        session.add(cw)
    return cw
