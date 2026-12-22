"""Release notes: after a deploy the bot itself tells the group what has changed.

To announce a release, append a Note to NOTES. Each note is posted once per chat on the first start
that has it; restarts and deploys without a new note stay silent.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass

from aiogram.exceptions import TelegramAPIError

from bot.context import AppContext
from bot.db.state import get_state, set_state

log = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class Note:
    id: str  # unique, never changed after a release
    text: str  # Telegram HTML, short


NOTES = [
    Note(
        "2026-12-22-roulette",
        "🎯 <b>Рулетка</b> для всього чату: /roulette відкриває стіл, ставити можуть усі, колесо одне на всіх. "
        "На число — <code>/bet 17 5</code>\n"
        "🎰 <b>Слот і дуель</b> тепер грають в одному повідомленні з кнопками, без спаму\n"
        "⭐️ <b>Рейтинг за активність</b> щоночі: топ-3 дня +5 / +3 / +2, решта, хто писав, +1\n"
        "🤐 <b>Мовчунам мінус</b>: −1, другий день поспіль −2 і так до −5 на день\n"
        "🎡 <b>Поле чудес</b> більше не губиться вгорі: поле саме повертається вниз чату\n"
        "🎟 <b>Лотерея</b> з кнопками і нагадуваннями: якщо грав лише один, гроші повертаються\n"
        "📋 <b>/menu</b> — погода, світло, статистика та ігри кнопками. Старі команди теж працюють",
    ),
]


async def announce_updates(app: AppContext, notes: list[Note] = NOTES) -> None:
    ids = [n.id for n in notes]
    for chat_id in app.settings.chats:
        if chat_id >= 0 or not notes:  # groups only
            continue
        key = f"whats_new:{chat_id}"
        async with app.sessionmaker() as session:
            last = await get_state(session, key)
        # a chat that has never seen notes gets only the latest one, not the whole history
        fresh = notes[ids.index(last) + 1 :] if last in ids else notes[-1:]
        if not fresh:
            continue
        text = "🆕 <b>Оновлення бота</b>\n\n" + "\n".join(n.text for n in fresh)
        try:
            await app.bot.send_message(chat_id, text)
        except TelegramAPIError as err:  # tried again on the next start
            log.warning("Failed to announce the update in %s: %s", chat_id, err)
            continue
        async with app.sessionmaker() as session:
            await set_state(session, key, notes[-1].id)
            await session.commit()
