"""Entry point: `python -m bot`."""

from __future__ import annotations

import asyncio
import logging
import time
from pathlib import Path

from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from apscheduler.schedulers.asyncio import AsyncIOScheduler

from bot.config import Settings, load_app_config
from bot.context import AppContext
from bot.db import create_engine_and_sessionmaker
from bot.db.migrate import upgrade_db
from bot.digest import send_digest
from bot.handlers import build_router
from bot.handlers.bank import collect_debts, levy_tick, open_banks, remind_debtors
from bot.handlers.blackjack import blackjack_tick
from bot.handlers.box import box_tick
from bot.handlers.common import COMMANDS
from bot.handlers.crash import crash_tick
from bot.handlers.daily_titles import summarize_titles
from bot.handlers.giveaway import finish_due_giveaways
from bot.handlers.lottery import remind_lottery
from bot.handlers.market import market_tick
from bot.handlers.reactions import announce_missed_titles
from bot.handlers.reminders import send_due_reminders
from bot.handlers.roulette import roulette_tick
from bot.handlers.wheel import start_rounds, wheel_tick
from bot.jobs.alerts import check_alerts
from bot.jobs.outages import check_outages
from bot.jobs.pinger import check_power
from bot.jobs.rewards import draw_lotteries, pay_daily_rewards, settle_banks
from bot.middlewares.retry import RetryAfterMiddleware
from bot.middlewares.stats import StatsMiddleware
from bot.middlewares.throttling import ThrottlingMiddleware
from bot.middlewares.words import WordsMiddleware
from bot.notify import Notifier
from bot.services.discord_watch import DiscordBridge
from bot.services.http import Http
from bot.whats_new import announce_updates

log = logging.getLogger("bot")
HEARTBEAT = Path("data/heartbeat")


def heartbeat() -> None:
    HEARTBEAT.parent.mkdir(parents=True, exist_ok=True)
    HEARTBEAT.write_text(str(int(time.time())))


def setup_scheduler(app: AppContext) -> AsyncIOScheduler:
    cfg = app.config
    sched = AsyncIOScheduler(
        timezone=cfg.tz, job_defaults={"coalesce": True, "max_instances": 1, "misfire_grace_time": 60}
    )
    sched.add_job(check_alerts, "interval", seconds=cfg.alerts.poll_seconds, args=[app], id="alerts")
    sched.add_job(check_power, "interval", seconds=cfg.pinger.interval_seconds, args=[app], id="pinger")
    sched.add_job(check_outages, "interval", minutes=cfg.outages.check_minutes, args=[app], id="outages")
    sched.add_job(
        send_digest,
        "cron",
        hour=cfg.digest.time.hour,
        minute=cfg.digest.time.minute,
        args=[app],
        id="digest",
        misfire_grace_time=600,
    )
    sched.add_job(
        pay_daily_rewards,
        "cron",
        hour=cfg.economy.rewards_time.hour,
        minute=cfg.economy.rewards_time.minute,
        second=5,
        args=[app],
        id="rewards",
        misfire_grace_time=3600,
    )
    sched.add_job(
        draw_lotteries,
        "cron",
        hour=cfg.economy.rewards_time.hour,
        minute=cfg.economy.rewards_time.minute,
        second=30,
        args=[app],
        id="lottery",
        misfire_grace_time=3600,
    )
    sched.add_job(
        settle_banks,
        "cron",
        hour=cfg.economy.rewards_time.hour,
        minute=cfg.economy.rewards_time.minute,
        second=15,
        args=[app],
        id="bank",
        misfire_grace_time=3600,
    )
    # catch up if the bot was down at payout time (all are idempotent)
    sched.add_job(pay_daily_rewards, args=[app], id="rewards_catchup")
    sched.add_job(draw_lotteries, args=[app], id="lottery_catchup")
    sched.add_job(settle_banks, args=[app], id="bank_catchup")
    sched.add_job(finish_due_giveaways, "interval", seconds=15, args=[app], id="giveaways")
    sched.add_job(send_due_reminders, "interval", seconds=15, args=[app], id="reminders")
    for i, t in enumerate(cfg.games.lottery.remind_times):
        sched.add_job(remind_lottery, "cron", hour=t.hour, minute=t.minute, args=[app], id=f"lottery_remind_{i}",
                      misfire_grace_time=300)  # fmt: skip
    for i, t in enumerate(cfg.bank.remind_times):
        sched.add_job(remind_debtors, "cron", hour=t.hour, minute=t.minute, args=[app, i], id=f"debt_remind_{i}",
                      misfire_grace_time=300)  # fmt: skip
    for i, t in enumerate(cfg.wheel.times):
        sched.add_job(start_rounds, "cron", hour=t.hour, minute=t.minute, args=[app], id=f"wheel_{i}",
                      misfire_grace_time=300)  # fmt: skip
    if cfg.daily_titles.summary:
        t = cfg.daily_titles.summary_time
        sched.add_job(summarize_titles, "cron", hour=t.hour, minute=t.minute, args=[app], id="titles_summary")
    sched.add_job(wheel_tick, "interval", seconds=30, args=[app], id="wheel_reveal")
    sched.add_job(roulette_tick, "interval", seconds=2, args=[app], id="roulette")
    sched.add_job(blackjack_tick, "interval", seconds=2, args=[app], id="blackjack")
    sched.add_job(crash_tick, "interval", seconds=2, args=[app], id="crash")
    sched.add_job(market_tick, "interval", seconds=20, args=[app], id="market")
    sched.add_job(box_tick, "interval", seconds=20, args=[app], id="box")
    sched.add_job(levy_tick, "interval", seconds=30, args=[app], id="levy")
    sched.add_job(collect_debts, "interval", seconds=15, args=[app], id="debts")
    sched.add_job(announce_missed_titles, "interval", seconds=30, args=[app], id="missed_titles")
    sched.add_job(app.cleaner.tick, "interval", seconds=15, args=[app.bot, app.sessionmaker], id="cleanup")
    sched.add_job(heartbeat, "interval", seconds=30, id="heartbeat")
    return sched


async def main() -> None:
    settings = Settings()
    logging.basicConfig(
        level=settings.log_level.upper(),
        format="%(asctime)s %(levelname)-7s %(name)s: %(message)s",
    )
    logging.getLogger("apscheduler").setLevel(logging.WARNING)
    config = load_app_config(settings.config_path)
    log.info(
        "Config: %d places, %d cameras, %d alert regions, digest at %s",
        len(config.places),
        len(config.cameras),
        len(config.alerts.regions),
        config.digest.time,
    )

    await asyncio.to_thread(upgrade_db, settings.database_url)
    engine, sessionmaker = create_engine_and_sessionmaker(settings.database_url)

    bot = Bot(settings.bot_token, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
    bot.session.middleware(RetryAfterMiddleware())
    http = Http()
    app = AppContext(
        settings=settings,
        config=config,
        bot=bot,
        sessionmaker=sessionmaker,
        http=http,
        notifier=Notifier(bot, settings.chats, settings.admins),
    )
    bot.session.middleware(app.cleaner.on_request)
    bot.session.middleware(app.latest.on_request)
    if not app.alerts.enabled:
        log.warning("ALERTS_TOKEN is empty: air-raid alerts are disabled")

    if settings.discord_token:
        chat_id = config.discord.chat_id or (settings.chats[0] if settings.chats else None)
        if chat_id is None:
            log.warning("DISCORD_TOKEN is set but there is no chat for Discord notifications")
        else:

            async def to_chat(text: str, old_id: int | None = None, chat_id: int = chat_id) -> int | None:
                return await app.latest.send_instead(bot, chat_id, text, old_id)

            app.discord = DiscordBridge(settings.discord_token, config.discord, to_chat)

    dp = Dispatcher(app=app)
    dp.message.outer_middleware(app.latest.on_message)
    dp.message.outer_middleware(StatsMiddleware())
    dp.message.outer_middleware(WordsMiddleware())
    dp.message.outer_middleware(app.cleaner.on_message)
    dp.callback_query.outer_middleware(app.cleaner.on_callback)
    dp.message.middleware(ThrottlingMiddleware())
    dp.include_router(build_router())

    scheduler = setup_scheduler(app)
    try:
        await bot.set_my_commands(COMMANDS)
        await app.notifier.admins_message("🎯 Бот запущено")
        heartbeat()
        scheduler.start()
        if app.discord:
            app.discord.start()
        await open_banks(app)
        await announce_updates(app)
        await bot.delete_webhook(drop_pending_updates=True)
        # message_reaction updates are only delivered when explicitly requested
        await dp.start_polling(bot, allowed_updates=dp.resolve_used_update_types())
    finally:
        scheduler.shutdown(wait=False)
        if app.discord:
            await app.discord.close()
        await http.close()
        await bot.session.close()
        await engine.dispose()


def run() -> None:
    try:
        asyncio.run(main())
    except (KeyboardInterrupt, SystemExit):
        log.info("Bot stopped")


if __name__ == "__main__":
    run()
