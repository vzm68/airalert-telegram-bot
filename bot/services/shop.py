"""Shop: admins list items (often real-life rewards), members buy them with kalets."""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from bot.config import EconomyConfig
from bot.db.models import Member, Purchase, ShopItem
from bot.services import bank
from bot.services.community import EconomyError, change_balance, ensure_member, money


async def add_item(
    session: AsyncSession, chat_id: int, title: str, price: int, stock: int | None, created_by: int
) -> ShopItem:
    if price <= 0:
        raise EconomyError("Ціна має бути більшою за нуль")
    if stock is not None and stock <= 0:
        raise EconomyError("Кількість має бути більшою за нуль")
    item = ShopItem(chat_id=chat_id, title=title.strip()[:128], price=price, stock=stock, created_by=created_by)
    session.add(item)
    await session.flush()
    return item


async def list_items(session: AsyncSession, chat_id: int) -> list[ShopItem]:
    rows = await session.scalars(
        select(ShopItem).where(ShopItem.chat_id == chat_id, ShopItem.active.is_(True)).order_by(ShopItem.price)
    )
    return list(rows.all())


async def remove_item(session: AsyncSession, chat_id: int, item_id: int) -> ShopItem | None:
    item = await session.get(ShopItem, item_id)
    if item is None or item.chat_id != chat_id or not item.active:
        return None
    item.active = False
    return item


async def buy(
    session: AsyncSession, chat_id: int, user_id: int, item_id: int, eco: EconomyConfig
) -> tuple[Purchase, Member]:
    item = await session.get(ShopItem, item_id, with_for_update=True)
    if item is None or item.chat_id != chat_id or not item.active:
        raise EconomyError("Цього товару вже немає в магазині")
    member = await ensure_member(session, chat_id, user_id, eco.start_balance)
    if member.balance < item.price:
        raise EconomyError(f"Не вистачає: потрібно {money(item.price, eco)}, а є {money(member.balance, eco)}")
    member = await change_balance(session, chat_id, user_id, -item.price, "shop", start_balance=eco.start_balance)
    await bank.deposit(session, chat_id, item.price)
    if item.stock is not None:
        item.stock -= 1
        if item.stock <= 0:
            item.active = False
    purchase = Purchase(chat_id=chat_id, item_id=item.id, user_id=user_id, price=item.price)
    session.add(purchase)
    await session.flush()
    purchase.item = item
    return purchase, member


async def recent_purchases(session: AsyncSession, chat_id: int, limit: int = 20) -> list[Purchase]:
    rows = await session.scalars(
        select(Purchase).where(Purchase.chat_id == chat_id).order_by(Purchase.id.desc()).limit(limit)
    )
    return list(rows.all())
