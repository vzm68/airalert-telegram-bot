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
        "2026-12-31-channel",
        "🎡 <b>Поле чудес</b>: після вгаданого слова одразу видно, скільки їх у тебе всього, "
        "і тепер є ще слово о 23:00",
    ),
    Note(
        "2027-01-01-exchange",
        "📊 <b>Бінарний опціон</b>, нова гра: /exchange або слово «біржа». Обери монету і вгадай, "
        "чи буде курс вище, чи нижче через годину, добу або тиждень. Іграйтє но не заігривайтєсь",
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
        if last is None:  # a new chat gets only the latest one, not the whole history
            fresh = notes[-1:]
        else:  # the last posted one may have been removed from the list as an old one: then all the rest are new
            fresh = notes[ids.index(last) + 1 :] if last in ids else notes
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
