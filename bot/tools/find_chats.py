"""Print the chats the bot has recently seen messages from, to fill CHATS in .env.

Add the bot to the group, write any message there, then (with the bot itself stopped):
    python -m bot.tools.find_chats
"""

from __future__ import annotations

import asyncio

from aiogram import Bot

from bot.config import Settings


async def main() -> None:
    bot = Bot(Settings().bot_token)
    try:
        me = await bot.get_me()
        print(f"Bot: @{me.username}")
        seen: dict[int, str] = {}
        for update in await bot.get_updates(limit=100, timeout=0):
            msg = update.message or update.my_chat_member or update.edited_message
            if msg is not None:
                chat = msg.chat
                seen[chat.id] = chat.title or chat.full_name or chat.type
        if not seen:
            print("No messages yet: add the bot to the group, write something there and run again.")
        for chat_id, title in seen.items():
            print(f"{chat_id}\t{title}")
    finally:
        await bot.session.close()


if __name__ == "__main__":
    asyncio.run(main())
