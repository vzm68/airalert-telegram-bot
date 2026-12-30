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
        "2026-12-25-borrow",
        "🤝 <b>Позика в учасника</b>: <code>/borrow @username 30</code> або у відповідь на повідомлення. "
        "Людина підтверджує чи відхиляє кнопкою. Без відсотків, повертати через /pay, можна частинами. "
        "Борги видно в балансі, статистиці та /rich\n"
        "🏦 <b>Борг банку</b> тепер видно з відсотками окремо: 120 (100 + 20 відсотків)\n"
        "💳 <b>Кредитний ліміт</b>: у кожного титулу свій, дивись /titles. У його межах можна добирати позику "
        "скільки завгодно разів, строк повернення рахується від першої\n"
        "🎁 <b>Бонус дня без команди</b>: /daily більше немає, калети приходять за перше повідомлення дня. "
        "Бот поставить на ньому 🎉, а скільки прийшло і яка серія, видно в балансі\n"
        "🧹 <b>Чистіший чат</b>: меню, банк, столи ігор та відповіді на команди самі зникають за кілька хвилин. "
        "Перекази, борги й результати розіграшів лишаються",
    ),
    Note(
        "2026-12-25-close-balance",
        "✖️ <b>Баланс можна закрити</b>: кнопка під ним прибирає і відповідь бота, і твою команду. "
        "Натиснути може той, хто питав",
    ),
    Note(
        "2026-12-29-discord-joins",
        "🔊 <b>Discord без спаму</b>: коли в голосовий заходять один за одним, бот лишає одне свіже повідомлення "
        "зі списком усіх, а попереднє прибирає\n"
        "🎙 <b>Голосове в Discord</b>: /say у відповідь на голосове, і бот зайде в канал, "
        "де найбільше людей, та програє його. Коштує 3 калети, до 60 секунд\n"
        "🏦 <b>Банк</b> став коротшим: лише каса, вкладники й боржники, а правила за кнопкою «Умови банку»\n"
        "🚨 <b>Рівні тривоги</b>: бот пише, жовтий рівень чи червоний, і повідомляє, коли він змінюється\n"
        "🚀 <b>Краш</b>, нова гра: /crash або слово «краш». Множник росте до x5, забери гроші, "
        "доки ракета не вибухнула. Ставка 5–25 калетів",
    ),
    Note(
        "2026-12-30-words",
        "🎡 <b>Поле чудес</b>: у /stats видно, скільки слів ти вгадав за весь час, "
        "а рейтинг показує «топ слів» або меню → Статистика → Слова\n"
        "🎖 <b>Титули дня</b>: щовечора о 23:55 бот підсумовує, хто які титули отримав\n",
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
