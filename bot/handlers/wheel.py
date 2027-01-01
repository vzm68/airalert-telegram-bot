"""«Поле чудес»: scheduled words, letters opening over time, guesses straight in the chat."""

from __future__ import annotations

import html
import logging
from datetime import UTC, datetime

from aiogram import F, Router
from aiogram.exceptions import TelegramAPIError
from aiogram.filters import Command, CommandObject
from aiogram.types import Message, ReactionTypeEmoji

from bot.context import AppContext
from bot.db.models import WheelGame
from bot.filters import IsAdmin
from bot.services import community, wheel
from bot.services.community import as_utc, money
from bot.services.titles import is_restricted, reputation_of
from bot.utils import mention, tg_name

log = logging.getLogger(__name__)
router = Router(name="wheel")
group_only = F.chat.type.in_({"group", "supergroup"})


def render(game: WheelGame, app: AppContext, new_letter: str | None = None) -> str:
    cfg, eco = app.config.wheel, app.config.economy
    now = datetime.now(app.config.tz)
    nxt = as_utc(game.next_reveal_at).astimezone(app.config.tz)
    when = nxt.strftime("%H:%M") if nxt.date() == now.date() else f"завтра о {nxt.strftime('%H:%M')}"
    limit = wheel.attempts_limit(game, cfg)
    attempts = f"🎯 Спроб у кожного: {limit}" if limit else "🎯 Спроби без обмежень"
    return (
        "🎡 <b>Поле чудес</b>\n"
        f"Категорія: {html.escape(game.category)}\n\n"
        + (f"🆕 Відкрилась буква <b>{new_letter.upper()}</b>\n\n" if new_letter else "")
        + f"<code>{wheel.board(game)}</code>\n\n"
        f"💰 Приз: <b>{money(wheel.prize(game, cfg), eco)}</b> (по {cfg.reward_per_letter} за закриту букву)\n"
        f"⏳ Наступна буква о {when}\n"
        f"{attempts} · пиши слово в чат!"
    )


async def post_board(app: AppContext, game: WheelGame, new_letter: str | None = None) -> None:
    """Send the board as a new message (so it is at the bottom of the chat) and remove the old one."""
    old = game.message_id
    try:
        sent = await app.bot.send_message(
            game.chat_id, render(game, app, new_letter), disable_notification=old is not None
        )
        game.message_id = sent.message_id
    except TelegramAPIError as err:
        log.warning("Failed to post wheel board: %s", err)
        return
    if old:
        try:
            await app.bot.delete_message(game.chat_id, old)
        except TelegramAPIError:
            pass  # no admin rights or too old: not a problem


async def _close_board(app: AppContext, game: WheelGame, footer: str) -> None:
    if not game.message_id:
        return
    text = (f"🎡 <b>Поле чудес</b>\nКатегорія: {html.escape(game.category)}\n\n"
            f"<code>{wheel.board(game, reveal_all=True)}</code>\n\n{footer}")  # fmt: skip
    try:
        await app.bot.edit_message_text(text, chat_id=game.chat_id, message_id=game.message_id)
    except TelegramAPIError:
        pass


async def start_rounds(app: AppContext) -> None:
    if not app.config.wheel.enabled:
        return
    now = datetime.now(app.config.tz)
    for chat_id in app.settings.chats:
        if chat_id >= 0:
            continue
        async with app.sessionmaker() as session:
            game, old = await wheel.start(session, chat_id, now, app.config.wheel)
            await session.commit()
        if old:
            await _close_board(app, old, "😶 Ніхто не вгадав")
            try:
                await app.bot.send_message(chat_id, f"😶 Попереднє слово ніхто не вгадав: <b>{old.word.upper()}</b>",
                                           disable_notification=True)  # fmt: skip
            except TelegramAPIError:
                pass
        await _repost(app, game)


async def _repost(app: AppContext, game: WheelGame, new_letter: str | None = None) -> None:
    await post_board(app, game, new_letter)
    async with app.sessionmaker() as session:
        row = await session.get(WheelGame, game.id)
        row.message_id = game.message_id
        await session.commit()


async def wheel_tick(app: AppContext) -> None:
    await reveal_due(app)
    await bump_boards(app)


async def bump_boards(app: AppContext) -> None:
    """Guesses and talk push the board up; bring it back so nobody has to scroll."""
    limit = app.config.wheel.bump_messages
    if not limit:
        return
    async with app.sessionmaker() as session:
        buried = await wheel.buried(session, limit)
    for g in buried:
        await _repost(app, g)


async def reveal_due(app: AppContext) -> None:
    cfg = app.config.wheel
    now = datetime.now(app.config.tz)
    async with app.sessionmaker() as session:
        games = await wheel.due(session, now)
        if not games:
            return
        if wheel.in_quiet(now.time(), cfg):  # e.g. after a restart at night: wait for the morning
            for g in games:
                g.next_reveal_at = wheel.quiet_end(now, cfg).astimezone(UTC)
            await session.commit()
            return
        done = {g.id: await wheel.reveal(session, g, now, cfg) for g in games}
        await session.commit()
    for g in games:
        if done[g.id]:
            await _close_board(app, g, "😶 Слово відкрилось повністю — ніхто не вгадав")
            try:
                await app.bot.send_message(g.chat_id, f"😶 Ніхто не вгадав: це було <b>{g.word.upper()}</b>",
                                           disable_notification=True)  # fmt: skip
            except TelegramAPIError:
                pass
            continue
        await _repost(app, g, new_letter=g.word[g.revealed[-1]])


# ------------------------------------------------------------------ commands


async def show_board(app: AppContext, chat_id: int) -> str | None:
    """Repost the current board; returns a text to show when there is no game now."""
    async with app.sessionmaker() as session:
        game = await wheel.active(session, chat_id)
    if game is None:
        now = datetime.now(app.config.tz)
        upcoming = sorted(t for t in app.config.wheel.times if t > now.time())
        when = upcoming[0].strftime("%H:%M") if upcoming else f"завтра о {min(app.config.wheel.times):%H:%M}"
        return f"🎡 Зараз слова немає. Наступне — о {when}"
    await _repost(app, game)
    return None


@router.message(Command("pole", "wheel"), group_only)
async def pole_cmd(message: Message, app: AppContext) -> None:
    if text := await show_board(app, message.chat.id):
        await message.reply(text)


@router.message(Command("addword"), IsAdmin())
async def addword_cmd(message: Message, command: CommandObject, app: AppContext) -> None:
    parts = (command.args or "").split(maxsplit=1)
    if not parts:
        await message.reply("Формат: <code>/addword слово категорія</code>, напр. <code>/addword шаурма 🍲 їжа</code>")
        return
    category = parts[1] if len(parts) > 1 else "❓ без категорії"
    try:
        async with app.sessionmaker() as session:
            cw = await wheel.add_word(session, parts[0], category, message.from_user.id)
            await session.commit()
    except ValueError as err:
        await message.reply(f"❌ {err}")
        return
    await message.reply(f"✅ Додано слово <b>{cw.word}</b> ({html.escape(cw.category)})")


# ------------------------------------------------------------------ guesses (registered last)


@router.message(group_only, F.text.regexp(wheel.GUESS_RE))
async def guess_message(message: Message, app: AppContext) -> None:
    cfg, eco = app.config.wheel, app.config.economy
    user = message.from_user
    if user is None or user.is_bot:
        return
    async with app.sessionmaker() as session:
        game = await wheel.active(session, message.chat.id)
        if game is None or not wheel.matches_board(wheel.normalize(message.text), game):
            return
        if is_restricted(await reputation_of(session, message.chat.id, user.id)):
            return  # «опущені» don't play
        result = await wheel.guess(session, game, user.id, message.text, cfg)
        member = None
        if result.outcome is wheel.Outcome.WIN:
            await community.touch_user(session, user)
            member = await community.change_balance(session, message.chat.id, user.id, result.reward, "wheel_win",
                                                    start_balance=eco.start_balance)  # fmt: skip
            words, place = await wheel.guessed(session, message.chat.id, user.id)
        await session.commit()

    match result.outcome:
        case wheel.Outcome.WIN:
            await _close_board(app, game, f"🏆 Вгадав(ла) {html.escape(tg_name(user))}: +{money(result.reward, eco)}")
            await message.reply(
                f"🎉 {mention(user.id, tg_name(user))} вгадує слово <b>{game.word.upper()}</b> "
                f"і отримує <b>+{money(result.reward, eco)}</b>!\n"
                f"🎡 Вгадано слів: <b>{words}</b> (#{place})\n\n💰 Баланс: {money(member.balance, eco)}"
            )
        case wheel.Outcome.WRONG:
            await _react(message, "👎")
        case wheel.Outcome.LAST_WRONG:
            await _react(message, "👎")
            await message.reply("🙅 Це була твоя остання спроба на це слово")
        case _:
            pass


async def _react(message: Message, emoji: str) -> None:
    try:
        await message.react([ReactionTypeEmoji(emoji=emoji)])
    except TelegramAPIError:
        pass
