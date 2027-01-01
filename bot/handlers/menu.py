"""/menu: one message with buttons instead of two dozen commands. Pages are edited in place."""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable

from aiogram import Router
from aiogram.enums import ButtonStyle
from aiogram.exceptions import TelegramAPIError
from aiogram.filters import Command
from aiogram.filters.callback_data import CallbackData
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, LinkPreviewOptions, Message
from aiogram.types import User as TgUser

from bot.context import AppContext
from bot.handlers import community, info
from bot.handlers.bank import show_bank
from bot.handlers.blackjack import open_table as open_blackjack
from bot.handlers.common import HELP
from bot.handlers.crash import open_table as open_crash
from bot.handlers.daily_titles import day_text
from bot.handlers.games import alert_text, delete_quietly, open_slot
from bot.handlers.home import alerts_text, outages_text, power_text, sensors_text
from bot.handlers.lottery import post_panel
from bot.handlers.market import open_panel as open_market
from bot.handlers.roulette import open_table
from bot.handlers.shop import shop_view
from bot.handlers.wheel import show_board
from bot.services.community import EconomyError

log = logging.getLogger(__name__)
router = Router(name="menu")

NO_PREVIEW = LinkPreviewOptions(is_disabled=True)
_menus: dict[int, int] = {}  # chat -> its latest menu message; an older one is removed


class MenuCb(CallbackData, prefix="menu"):
    page: str


# (page, button) of every section; a page is either in PAGES (text in place) or in ACTIONS (a new message)
SECTIONS: dict[str, tuple[str, list[tuple[str, str]]]] = {
    "home": (
        "🏠 <b>Дім</b>",
        [("weather", "🌤 Погода"), ("alerts", "🚨 Тривоги"), ("power", "💡 Світло"), ("outages", "🔌 Графіки"),
         ("sensors", "🌡 Датчики")],
    ),
    "money": ("💱 <b>Курси</b>", [("currency", "💵 Валюта"), ("crypto", "🪙 Крипта")]),
    "stats": (
        "📊 <b>Статистика</b>",
        [("me", "👤 Я"), ("chat", "📈 Чат"), ("top_today", "🏆 День"), ("top_week", "🏆 Тиждень"),
         ("top_month", "🏆 Місяць"), ("top_all", "🏆 Весь час"), ("words", "🎡 Слова"),
         ("rich", "💰 Багатії"), ("rep", "⭐️ Репутація"),
         ("titles", "🏷 Титули"), ("day", "🎖 Титули дня")],
    ),
    "games": (
        "🎮 <b>Ігри</b>\n\nКнопка відкриє гру в чаті. Командами:\n"
        "⚔️ <code>/duel @user 10</code> — дуель на кубиках\n"
        "🎁 <code>/random 1h Пиво</code> — розіграш",
        [("slot", "🎰 Слот"), ("roulette", "🎯 Рулетка"), ("blackjack", "🃏 Блекджек"),
         ("crash", "🚀 Краш"), ("market", "📊 Біржа"), ("lottery", "🎟 Лотерея"),
         ("pole", "🎡 Поле чудес"), ("shop", "🛒 Магазин"), ("bank", "🏦 Банк")],
    ),
}  # fmt: skip
ROOT = [("home", "🏠 Дім"), ("money", "💱 Курси"), ("stats", "📊 Статистика"), ("games", "🎮 Ігри"),
        ("discord", "🎮 Discord"), ("help", "❓ Усі команди")]  # fmt: skip
GROUP_SECTIONS = {"stats", "games"}
PARENT = {page: section for section, (_, buttons) in SECTIONS.items() for page, _ in buttons}

Page = Callable[[AppContext, int, TgUser], Awaitable[str]]


async def _help(_app: AppContext, _chat: int, _user: TgUser) -> str:
    return HELP


PAGES: dict[str, Page] = {
    "weather": lambda app, chat, user: info.weather_text(app),
    "currency": lambda app, chat, user: info.currency_text(app),
    "crypto": lambda app, chat, user: info.crypto_text(app),
    "discord": lambda app, chat, user: info.discord_text(app),
    "alerts": lambda app, chat, user: alerts_text(app),
    "power": lambda app, chat, user: power_text(app),
    "outages": lambda app, chat, user: outages_text(app),
    "sensors": lambda app, chat, user: sensors_text(app),
    "me": lambda app, chat, user: community.stats_text(app, chat, user.id),
    "chat": lambda app, chat, user: community.chatstats_text(app, chat),
    "rich": lambda app, chat, user: community.rich_text(app, chat),
    "rep": lambda app, chat, user: community.rep_text(app, chat),
    "titles": lambda app, chat, user: community.titles_text(app),
    "day": lambda app, chat, user: day_text(app, chat),
    "top_today": lambda app, chat, user: community.top_text(app, chat, user.id, "today"),
    "top_week": lambda app, chat, user: community.top_text(app, chat, user.id, "week"),
    "top_month": lambda app, chat, user: community.top_text(app, chat, user.id, "month"),
    "top_all": lambda app, chat, user: community.top_text(app, chat, user.id, "all"),
    "words": lambda app, chat, user: community.words_text(app, chat, user.id),
    "help": _help,
}


# ------------------------------------------------------------------ actions: post something new in the chat
# They return a text for the alert when there is nothing to open.


async def _slot(app: AppContext, chat_id: int, user: TgUser) -> str | None:
    await open_slot(app.bot, app, chat_id, user, None)
    return None


async def _roulette(app: AppContext, chat_id: int, user: TgUser) -> str | None:
    await open_table(app.bot, app, chat_id, user)
    return None


async def _blackjack(app: AppContext, chat_id: int, user: TgUser) -> str | None:
    await open_blackjack(app.bot, app, chat_id, user)
    return None


async def _crash(app: AppContext, chat_id: int, user: TgUser) -> str | None:
    await open_crash(app.bot, app, chat_id, user)
    return None


async def _market(app: AppContext, chat_id: int, user: TgUser) -> str | None:
    await open_market(app.bot, app, chat_id, user)
    return None


async def _bank(app: AppContext, chat_id: int, user: TgUser) -> str | None:
    await show_bank(app.bot, app, chat_id)
    return None


async def _lottery(app: AppContext, chat_id: int, user: TgUser) -> str | None:
    await post_panel(app, chat_id)
    return None


async def _pole(app: AppContext, chat_id: int, user: TgUser) -> str | None:
    return await show_board(app, chat_id)


async def _shop(app: AppContext, chat_id: int, user: TgUser) -> str | None:
    text, keyboard = await shop_view(app, chat_id)
    await app.bot.send_message(chat_id, text, reply_markup=keyboard)
    return None


ACTIONS: dict[str, Callable[[AppContext, int, TgUser], Awaitable[str | None]]] = {
    "slot": _slot, "roulette": _roulette, "blackjack": _blackjack, "crash": _crash, "market": _market,
    "lottery": _lottery, "pole": _pole, "shop": _shop, "bank": _bank,
}  # fmt: skip


# ------------------------------------------------------------------ view


def _rows(buttons: list[tuple[str, str]], width: int = 2, current: str = "") -> list[list[InlineKeyboardButton]]:
    row = [
        InlineKeyboardButton(
            text=text,
            callback_data=MenuCb(page=page).pack(),
            style=ButtonStyle.PRIMARY if page == current else None,
        )
        for page, text in buttons
    ]
    return [row[i : i + width] for i in range(0, len(row), width)]


def keyboard(page: str, app: AppContext, group: bool) -> InlineKeyboardMarkup:
    section = page if page in SECTIONS else PARENT.get(page)
    if section:
        buttons = [b for b in SECTIONS[section][1] if b[0] != "sensors" or app.tuya.enabled]
        rows = _rows(buttons, current=page)
    elif page == "root":
        rows = _rows([b for b in ROOT if group or b[0] not in GROUP_SECTIONS])
    else:
        rows = []
    last = [("close", "✖️ Закрити")] if page == "root" else [("root", "⬅️ Меню"), ("close", "✖️ Закрити")]
    return InlineKeyboardMarkup(inline_keyboard=[*rows, *_rows(last)])


ROOT_TEXT = "📋 <b>Меню</b>\n\nОбирай розділ 👇"


@router.message(Command("menu"), flags={"throttle": 3})
async def menu_cmd(message: Message, app: AppContext) -> None:
    chat_id = message.chat.id
    sent = await message.answer(ROOT_TEXT, reply_markup=keyboard("root", app, message.chat.type != "private"))
    old, _menus[chat_id] = _menus.get(chat_id), sent.message_id
    await delete_quietly(message)
    if old:
        try:
            await app.bot.delete_message(chat_id, old)
        except TelegramAPIError:
            pass  # already closed


@router.callback_query(MenuCb.filter())
async def menu_button(callback: CallbackQuery, callback_data: MenuCb, app: AppContext) -> None:
    msg, user, page = callback.message, callback.from_user, callback_data.page
    if msg is None:
        await callback.answer("Меню застаріло, відкрий нове: /menu", show_alert=True)
        return
    group = msg.chat.type != "private"
    if not (msg.chat.id in app.settings.chats or (not group and user.id in app.settings.admins)):
        await callback.answer()
        return
    if not group and (page in GROUP_SECTIONS or PARENT.get(page) in GROUP_SECTIONS):
        await callback.answer("Це працює в груповому чаті", show_alert=True)
        return

    if page == "close":
        await callback.answer()
        await _remove(app, msg.chat.id, msg.message_id)
        return
    if action := ACTIONS.get(page):
        try:
            problem = await action(app, msg.chat.id, user)
        except EconomyError as err:
            problem = str(err)
        if problem:
            await callback.answer(alert_text(problem), show_alert=True)
            return
        await callback.answer()
        await _remove(app, msg.chat.id, msg.message_id)  # the game is below, the menu is no longer needed
        return

    await callback.answer()  # before the text: some pages wait for external APIs
    if page in SECTIONS:
        text = SECTIONS[page][0]
    elif page in PAGES:
        text = await PAGES[page](app, msg.chat.id, user)
    else:
        page, text = "root", ROOT_TEXT
    try:
        await msg.edit_text(text, reply_markup=keyboard(page, app, group), link_preview_options=NO_PREVIEW)
    except TelegramAPIError as err:
        if "not modified" not in str(err):  # the same page was pressed twice
            log.warning("Failed to show menu page %s: %s", page, err)


async def _remove(app: AppContext, chat_id: int, message_id: int) -> None:
    if _menus.get(chat_id) == message_id:
        del _menus[chat_id]
    try:
        await app.bot.delete_message(chat_id, message_id)
    except TelegramAPIError as err:
        log.warning("Failed to delete the menu: %s", err)
