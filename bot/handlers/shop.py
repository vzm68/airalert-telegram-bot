"""/shop: buy admin-defined items for kalets."""

from __future__ import annotations

import html
import re

from aiogram import F, Router
from aiogram.filters import Command, CommandObject
from aiogram.filters.callback_data import CallbackData
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

from bot.context import AppContext
from bot.db.models import ShopItem, User
from bot.filters import AllowedCallback, IsAdmin
from bot.handlers.games import delete_quietly
from bot.services import community, shop
from bot.services.community import EconomyError, money
from bot.services.titles import ensure_active, is_restricted
from bot.utils import mention, tg_name

router = Router(name="shop")
router.callback_query.filter(AllowedCallback())
group_only = F.chat.type.in_({"group", "supergroup"})


class ShopCb(CallbackData, prefix="shop"):
    action: str  # ask | buy | no | close
    item_id: int = 0
    user_id: int = 0


def stock_text(stock: int | None) -> str:
    return "" if stock is None else f" · залишилось {stock}"


async def shop_view(app: AppContext, chat_id: int) -> tuple[str, InlineKeyboardMarkup | None]:
    eco = app.config.economy
    async with app.sessionmaker() as session:
        items = await shop.list_items(session, chat_id)
    if not items:
        hint = "\nАдмін може додати товар: <code>/additem 50 Пиво від Віталія</code>"
        return "🛒 Магазин поки порожній" + hint, None
    lines = ["🛒 <b>Магазин</b>\n"]
    lines += [
        f"<code>#{i.id}</code> {html.escape(i.title)} — <b>{money(i.price, eco)}</b>{stock_text(i.stock)}"
        for i in items
    ]
    lines.append("\nНатисни на товар, щоб купити 👇")
    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text=f"🛒 {i.title} — {i.price}", callback_data=ShopCb(action="ask", item_id=i.id).pack()
                )
            ]
            for i in items
        ]
        + [[InlineKeyboardButton(text="✖️ Закрити", callback_data=ShopCb(action="close").pack())]]
    )
    return "\n".join(lines), kb


@router.message(Command("shop"), group_only)
async def shop_cmd(message: Message, app: AppContext) -> None:
    text, kb = await shop_view(app, message.chat.id)
    await message.answer(text, reply_markup=kb)
    if kb:
        await delete_quietly(message)


@router.callback_query(ShopCb.filter(F.action == "close"))
async def shop_close(callback: CallbackQuery) -> None:
    await callback.answer()
    await delete_quietly(callback.message)


@router.callback_query(ShopCb.filter(F.action == "ask"))
async def shop_ask(callback: CallbackQuery, callback_data: ShopCb, app: AppContext) -> None:
    eco = app.config.economy
    user = callback.from_user
    async with app.sessionmaker() as session:
        item = await session.get(ShopItem, callback_data.item_id)
        await community.touch_user(session, user)
        member = await community.ensure_member(session, callback.message.chat.id, user.id, eco.start_balance)
        await session.commit()
    if item is None or not item.active:
        await callback.answer("Цього товару вже немає", show_alert=True)
        return
    if is_restricted(member.reputation):
        title = app.config.reputation.restricted_title
        await callback.answer(f"🚫 Твій титул «{title}» — магазин закритий, доки репутація < 0", show_alert=True)
        return
    if member.balance < item.price:
        await callback.answer(f"Не вистачає: потрібно {item.price}, а в тебе {member.balance}", show_alert=True)
        return
    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="✅ Купити", callback_data=ShopCb(action="buy", item_id=item.id, user_id=user.id).pack()
                ),
                InlineKeyboardButton(
                    text="✖️ Ні", callback_data=ShopCb(action="no", item_id=item.id, user_id=user.id).pack()
                ),
            ]
        ]
    )
    question = await callback.message.answer(
        f"🛒 {mention(user.id, tg_name(user))}, купити «{html.escape(item.title)}» за {money(item.price, eco)}?\n"
        f"На рахунку: {money(member.balance, eco)}",
        reply_markup=kb,
    )
    app.cleaner.later(question.chat.id, question.message_id, app.config.cleanup.panels, panel=True)
    await callback.answer()


@router.callback_query(ShopCb.filter(F.action.in_({"buy", "no"})))
async def shop_confirm(callback: CallbackQuery, callback_data: ShopCb, app: AppContext) -> None:
    if callback.from_user.id != callback_data.user_id:
        await callback.answer("Це не твоя покупка 🙂", show_alert=True)
        return
    if callback_data.action == "no":
        await callback.message.delete()
        await callback.answer("Скасовано")
        return
    eco = app.config.economy
    try:
        async with app.sessionmaker() as session:
            await ensure_active(session, callback.message.chat.id, callback.from_user.id, app.config.reputation)
            purchase, member = await shop.buy(
                session, callback.message.chat.id, callback.from_user.id, callback_data.item_id, eco
            )
            await session.commit()
    except EconomyError as err:
        await callback.answer(str(err), show_alert=True)
        await callback.message.delete()
        return
    buyer = html.escape(tg_name(callback.from_user))
    title = html.escape(purchase.item.title)
    await callback.message.edit_text(
        f"🛍 <b>{buyer}</b> купує «{title}» за {money(purchase.price, eco)}!\nЗалишок: {money(member.balance, eco)}"
    )
    await callback.answer("Куплено!")
    await app.notifier.admins_message(
        f"🛍 Покупка <code>#{purchase.id}</code>: {buyer} — «{title}» ({money(purchase.price, eco)})"
    )


# ------------------------------------------------------------------ admin


ADDITEM_RE = re.compile(r"^(\d+)\s+(?:[xх](\d+)\s+)?(.+)$", re.IGNORECASE | re.DOTALL)


@router.message(Command("additem"), group_only, IsAdmin())
async def additem_cmd(message: Message, command: CommandObject, app: AppContext) -> None:
    m = ADDITEM_RE.match((command.args or "").strip())
    if not m:
        await message.reply(
            "Додати товар: <code>/additem ціна [xкількість] назва</code>\n"
            "Напр.: <code>/additem 50 Пиво від Віталія</code> або <code>/additem 30 x3 Кава</code>"
        )
        return
    price, stock, title = int(m.group(1)), int(m.group(2)) if m.group(2) else None, m.group(3)
    try:
        async with app.sessionmaker() as session:
            item = await shop.add_item(session, message.chat.id, title, price, stock, message.from_user.id)
            await session.commit()
    except EconomyError as err:
        await message.reply(f"❌ {err}")
        return
    await message.reply(
        f"✅ Додано <code>#{item.id}</code> «{html.escape(item.title)}» — "
        f"{money(item.price, app.config.economy)}{stock_text(item.stock)}"
    )


@router.message(Command("delitem"), group_only, IsAdmin())
async def delitem_cmd(message: Message, command: CommandObject, app: AppContext) -> None:
    arg = (command.args or "").strip().lstrip("#")
    if not arg.isdigit():
        await message.reply("Прибрати товар: <code>/delitem 3</code> (номер з /shop)")
        return
    async with app.sessionmaker() as session:
        item = await shop.remove_item(session, message.chat.id, int(arg))
        await session.commit()
    await message.reply(f"🗑 Прибрано «{html.escape(item.title)}»" if item else "Такого товару немає")


@router.message(Command("purchases"), group_only, IsAdmin())
async def purchases_cmd(message: Message, app: AppContext) -> None:
    async with app.sessionmaker() as session:
        rows = await shop.recent_purchases(session, message.chat.id)
        names = {}
        for p in rows:
            u = await session.get(User, p.user_id)
            names[p.user_id] = u.display_name if u else str(p.user_id)
    if not rows:
        await message.reply("Покупок ще не було")
        return
    tz = app.config.tz
    lines = ["🧾 <b>Останні покупки</b>\n"]
    for p in rows:
        when = community.as_utc(p.created_at).astimezone(tz).strftime("%d.%m %H:%M")
        lines.append(
            f"<code>#{p.id}</code> {when} · {html.escape(names[p.user_id])} — {html.escape(p.item.title)} ({p.price})"
        )
    await message.reply("\n".join(lines))
