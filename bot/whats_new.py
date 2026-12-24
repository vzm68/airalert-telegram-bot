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
    Note(
        "2026-12-23-titles",
        "🏷 <b>Титули</b>: про пониження тепер теж завжди повідомляється. "
        "Якщо мінусів було кілька поспіль, прийде одне повідомлення з підсумком. "
        "І жодного спаму, якщо хтось ставить і прибирає реакцію, як деякі гниди тут\n"
        "🏆 <b>Топ дня</b>: калети +10 / +5 / +3, решті, хто писав, тепер +1. Рейтинг топ-3 теж +10 / +5 / +3\n"
        "🎞 <b>Гіфки рахуються</b> як повідомлення. Але за спам гіфками чи короткими повідомленнями "
        "попереджу і 10 хвилин нічого не рахуватиму і єбало теж буде бите\n"
        "🎯 <b>Рулетка</b>: під результатом тепер є кнопка «Закрити», щоб прибрати повідомлення",
    ),
    Note(
        "2026-12-23-blackjack",
        "🃏 <b>Блекджек</b> ! ! ! для всього чату: /blackjack відкриває стіл, далі все кнопками. "
        "Кожен грає проти дилера, ходять усі одночасно. Перемога 1:1, блекджек 3:2. Спліту не має, щоб не засирати.",
    ),
    Note(
        "2026-12-23-bank",
        "🏦 <b>Банк</b>: програне в іграх, комісії та покупки в магазині більше не згорають, а йдуть у банк чату. "
        "З нього платяться виграші в слоті, рулетці та блекджеку\n"
        "💸 <b>Позики</b>: /bank, на 7 днів, повертати на 20% більше. Борг забереться сам, коли вистачить калетів. "
        "Що вища репутація, то більший ліміт можна взяти на лудку. Прострочив — −2 репутації щодня\n"
        "📥 <b>Депозит</b>: +10% за тиждень, забрати можна будь-коли, але не факт що я тобі щось віддам",
    ),
    Note(
        "2026-12-23-hourly-wheel",
        "🎡 <b>Поле чудес</b> тепер щогодини, з 9:00 до 22:00. Букви відкриваються кожні 10 хвилин, "
        "приз — 1 калет за закриту букву щоб з жируне бісились\n"
        "🧾 <b>Рулетка і блекджек</b>: у результаті видно ставку, виплату і скільки ти в плюсі\n"
        "🎁 <b>Скринька</b>: двічі на день у випадковий час. Хто перший натисне, забирає від 1 до 7 калетів\n"
        "💬 <b>Команди словами</b>: просто напиши «баланс», «рейтинг», «топ чату», «топ дня», «багаті», «стата», "
        "«рулетка», «21» (блекджек), «слот» або «банк».",
    ),
    Note(
        "2026-12-23-repay",
        "🏦 <b>Борг банку</b> тепер можна повертати частинами: <code>/repay 20</code> або кнопкою в /bank. ",
    ),
    Note(
        "2026-12-24-paid-titles",
        "🎖 <b>Титули дня</b>: призначити новий («Хто … дня?») коштує 1 калет. "
        "Не подобається свій — зніми його кнопкою під повідомленням за 2 калети\n"
        "⭐️ <b>Репутація без накруток</b>: 4 реакції поспіль одній людині рахуються, далі пауза 5 хвилин. "
        "Спасибі Жені.\n"
        "💼 <b>Банк і багаті дасть трохи більше інфи</b>: /bank показує вкладників, а /rich — хто скільки винен",
    ),
    Note(
        "2026-12-24-one-till",
        "📥 <b>Депозити тепер працюють на нас</b>: +15% за тиждень замість 10%, але лежать у спільній касі :). "
        "Якщо каса порожня, банк чесно скаже, що він у скрутному становищі, і поставить у чергу на виплату. "
        "А боржників на лічильник. "
        "Сберкаса працює!\n"
        "✂️ <b>Боржникам</b>: раз на день банк списує 10% балансу в рахунок боргу, "
        "а якщо прострочено, то 25%",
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
