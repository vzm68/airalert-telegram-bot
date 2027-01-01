from functools import cache

from aiogram import Router

from bot.filters import AllowedChat
from bot.handlers import (
    admin,
    bank,
    blackjack,
    box,
    channel,
    common,
    community,
    crash,
    daily_titles,
    games,
    giveaway,
    home,
    info,
    lending,
    lottery,
    market,
    menu,
    reactions,
    reminders,
    roulette,
    say,
    shop,
    wheel,
)


@cache  # handler modules hold module-level routers, which can be attached only once
def build_router() -> Router:
    root = Router(name="root")
    # admin first: /chatid works in any chat for admins (useful during setup)
    root.include_router(admin.router)
    allowed = Router(name="allowed")
    allowed.message.filter(AllowedChat())
    allowed.include_routers(
        common.router,
        menu.router,
        info.router,
        home.router,
        community.router,
        shop.router,
        games.router,
        roulette.router,
        blackjack.router,
        crash.router,
        market.router,
        bank.router,
        lending.router,
        box.router,
        lottery.router,
        giveaway.router,
        daily_titles.router,
        reminders.router,
        say.router,
        wheel.router,  # last: plain one-word messages may be guesses
    )
    root.include_router(allowed)
    root.include_router(reactions.router)
    root.include_router(channel.router)
    return root
