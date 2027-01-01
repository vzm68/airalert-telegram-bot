# Air-alert Telegram bot

A private Telegram bot for a group chat. It does the following:

- 🚨 **Air-raid alerts**: start, level (yellow or red) and its changes, end with the duration (via [alerts.in.ua](https://alerts.in.ua)).
- 💡 **Power monitoring**: pings home routers' static IPs and reports when power goes off or comes back, with a hint from the outage schedule.
- 🔌 **Outage schedules**: YASNO for Kyiv, DTEK for Kyiv region. `/outages` shows them, and the bot posts when a schedule is published or changed.
- ☀️ **Morning digest** at 09:00, in one message: weather, the night's alerts, power, schedules, sensors, exchange rates and crypto.
- 📊 **Group statistics**: messages per member for today, 7 days, 30 days and all time, plus activity ratings. Stickers, emoji-only messages and commands are not counted. More than 5 GIFs or tiny messages in a minute bring a warning, and that member's messages are not counted for 10 minutes.
- 💰 **Kalet economy**: everyone starts with 10. Every night the day's top 3 get +10 / +5 / +3 and everyone else who wrote gets +1. `/pay` sends kalets to another member.
- 🛒 **Shop**: admins add items (often real-life ones), members buy them with kalets.
- 🎰 **Games**: `/slot` (one message with buttons per player), dice duels `/duel` (played inside the challenge message), a daily lottery `/lottery` (one shared message with buy buttons, reminders during the day once somebody has bought a ticket, full refund if there was only one player), European roulette `/roulette`: one shared table, anyone bets with buttons for 60 seconds (numbers: `/bet 17 5`), one spin for all; blackjack `/blackjack`: one shared table, everybody plays against the dealer at the same time with buttons (hit, stand, double), a win pays 1:1 and a blackjack 3:2; crash `/crash`: one shared rocket, the multiplier grows in steps up to x5 and everybody taps to take the money before it explodes (the bank's edge is 5%, a round can't cost the bank more than 10% of the till).
- 📊 **Exchange** `/exchange`: will BTC, ETH, SOL or DOGE be higher or lower in an hour, a day or a week? Stakes go by 10 kalets, a right guess pays ×1.9, a wrong one goes to the bank, an unchanged price returns the stake. The result is decided by the Binance price at that very second. All open bets together can't win more than half of the bank's own money.
- 🏦 **Bank** `/bank`: losses in games, fees and shop spending go to the group's bank, and it pays the winnings in slot, roulette and blackjack (if it is empty, the game adds the rest). It starts with 10 kalets per member active in the last 7 days; while it has less, it gets +1 a day per member who wrote.
  - Loans: buttons or `/loan 30`, for 7 days at 20% interest, at most half of the bank. Every title has its credit limit (`loan` in `[reputation] titles`, 10 to 300); within it a member can take more at any time, the day of return stays that of the first loan. The debt is taken automatically once the balance covers it plus a reserve of 20% of the loan; `/repay` returns it earlier, `/repay 20` a part of it. No transfers or deposits while in debt; once a day at a random moment 10% of the balance (25% when overdue) goes towards the debt; debtors are reminded at 12:00 and 19:00; an overdue debt costs 2 reputation a day (never below 0).
  - Loans between members: `/borrow @user 30` (or as a reply), the lender agrees or refuses with a button. No interest and no due day; `/pay` to the lender covers the debt first. Members who owe the bank can't lend, and can `/pay` only to give such a debt back. Personal debts are shown in `/balance`, `/stats` and `/rich`.
  - Deposits: `/deposit 30`, `/withdraw [30]`, +15% a week, added every night to kalets that have stayed since the previous night. Deposits are part of the bank's money. If there is not enough to give one back, the rest waits in a queue and is paid automatically; until then there are no loans and no boxes.
- 🧹 **Clean chat**: unused panels, finished game tables, answers to showing commands (with the command itself) and errors are deleted after 1–5 minutes (`[cleanup]`). Transfers, loans, results of duels, draws and titles, alerts and notifications stay. An answer somebody has replied to stays too.
- 🎁 **Daily bonus**: the first message of the day (not a sticker, emoji or command) brings a random 1–3 kalets, +1 for each consecutive day (up to +7). The bot marks that message with 🎉; the sum and the streak are in `/balance` and `/stats`.
- ⏰ **Reminders**: `/remind 30m зняти пральку`, `/remind 18:00 @user забрати посилку`, `/remind завтра 9:00 …`, `/remind 25.12 10:00 …`; as a reply it reminds about that message. `/reminders` lists and cancels.
- 🎁 **Box**: twice a day at a random moment between 09:00 and 23:00; whoever taps first gets 1 to 7 kalets from the bank. Admins post an extra one with `/box`.
- 🎡 **Поле чудес**: every hour from 09:00 to 23:00 a word appears with one letter open and a category hint; a new letter opens every 10 minutes (not at night). The first to write the word in the chat gets 1 kalet per letter still hidden. Each member has as many attempts as the word has letters. ~900 built-in words, admins add more with `/addword`. `/pole` shows the board, `/top слова` who has guessed how many words (also in `/stats`).
- 🎖 **Titles of the day**: «Хто сніговик дня?» or `/day сніговик` gives the title to a random active member until midnight for 1 kalet; the holder can drop it with a button for 2. Both go to the bank. `/day` lists today's titles; at 23:55 the bot posts who got which.
- 📢 **Channel posts**: make the bot an admin of your channel (no rights are needed) and it forwards every new post to the group; remove it to stop. Works only when a member of `ADMINS` adds it.
- 🎁 **Giveaways**: `/random 1h Сюрстремінг` posts a message with a join button, and a random winner is picked when time is up.
- ⭐️ **Reputation from reactions**: 👍 ❤️ 🔥 on someone's message gives the author +1, 👎 💩 gives −1. Every night the day's top 3 also get +10 / +5 / +3 and everyone else who wrote gets +1; votes for the same person count 4 at a time, then not for 5 minutes; silent members lose 1, then 2, then 3… for each silent day in a row (at most 5 a day). Reputation gives a title (`/titles`). Below 0 the title is «опущений», and that member is locked out of games, the shop, transfers, giveaways, daily rewards and voting.
- 🌡 Weather (Open-Meteo), 💱 NBU and Monobank rates, 🪙 crypto (Binance), 🏠 Tuya sensors, 📷 RTSP cameras.
- 🎙 `/say` in reply to a voice message: the bot joins the Discord voice channel with most people and plays it there (3 kalets, needs the *Connect* and *Speak* permissions and ffmpeg).
- 🎮 Discord: `/discord` shows who is online and in voice; the main chat is told when someone joins a voice channel (joins in a row are one message), starts streaming, or when everyone has left.

Stack: Python 3.13, aiogram 3, APScheduler, SQLAlchemy + SQLite (Alembic migrations), Docker.

## Configuration

| File | What goes in it | In git? |
|---|---|---|
| `.env` | tokens: `BOT_TOKEN`, `ADMINS`, `CHATS`, `ALERTS_TOKEN`, `TUYA_*`, `DISCORD_TOKEN` | no, see `.env.example` |
| `config.toml` | addresses (IP, outage queue, sensors), cameras, alert regions, digest time | no, see `config.example.toml` |

Where to get the keys:
- `BOT_TOKEN`: @BotFather → `/mybots` → bot → *API Token* (or `/revoke` for a new one).
- `ALERTS_TOKEN`: request at https://alerts.in.ua/api-request.
- `TUYA_ACCESS_ID` / `TUYA_ACCESS_SECRET`: https://iot.tuya.com → Cloud → project → Overview. The free *IoT Core* subscription has to be renewed every 6 months.
- `DISCORD_TOKEN`: https://discord.com/developers/applications → New Application → Bot → Reset Token. On the same tab enable **Presence Intent** and **Server Members Intent**, then invite the bot via OAuth2 → URL Generator (scope `bot`, permission *View Channels*). Put the server ID into `[discord] guild_id` in `config.toml`.
- A chat's id: add the bot to the group and send `/chatid` from an admin account.

## Run

```bash
cp .env.example .env && cp config.example.toml config.toml   # fill both in
docker compose up -d --build
docker compose logs -f
```

Check the cameras (ffprobe plus a test snapshot saved to `data/`):

```bash
docker compose run --rm bot python -m bot.tools.check_rtsp
docker compose run --rm bot python -m bot.tools.check_rtsp "rtsp://user:pass@host:554/stream"
```

Local development without Docker (ffmpeg is needed for the camera):

```bash
python -m venv .venv && .venv/bin/pip install -e ".[dev]"
.venv/bin/pytest && .venv/bin/ruff check .
.venv/bin/python -m bot
```

## Commands

`/menu` opens everything below with buttons, edited in one message. The "/" list in Telegram shows only the most used commands.

`/weather` `/currency` `/crypto [SYMBOL]` `/alerts` `/power` `/outages` `/sensors` `/cam [id]` `/camv [id]` `/help`
Plain words work like commands when a message has nothing else: `баланс`, `рейтинг`, `топ чату`, `топ дня`, `багаті`, `статистика`/`стата`, `рулетка`, `21`, `слот`, `банк` (see `bot/middlewares/words.py`).

Group only: `/stats` (yours, or someone else's when sent as a reply), `/top [день|тиждень|місяць|все|слова]`, `/chatstats`, `/balance`, `/pay`, `/rich`, `/rep`, `/shop`, `/slot N`, `/duel @user N`, `/lottery [N]`, `/roulette`, `/bet 17 5`, `/blackjack`, `/crash`, `/exchange`, `/bank`, `/loan 30`, `/repay [20]`, `/borrow @user 30`, `/deposit 30`, `/withdraw [30]`, `/random [15m|2h|1d] [x3] prize`.
Admins only: `/system` `/digest` (preview) `/camcheck` `/chatid` `/give` (add or remove kalets), `/additem price [xqty] title`, `/delitem id`, `/purchases`.

**Statistics and reactions need the bot to be a group admin.** In privacy mode a regular bot sees only commands and gets no reaction updates. Admin rights solve both, and no extra permissions are needed.

The bot answers only in chats listed in `CHATS` and in private messages from `ADMINS`. Errors from external APIs go to admins once, plus a "working again" message on recovery.

## Local testing

Changes are tried locally with a separate test bot and a test group before they go to `main`:
the local `.env` holds the test bot's `BOT_TOKEN`, the test group in `CHATS` and its own `DATABASE_URL`
(production values stay on the server). To find the group id, add the bot to it, write a message and run
`python -m bot.tools.find_chats` while the bot is stopped.

## Deployment

On push to `main`, GitHub Actions runs ruff and pytest, builds the image into GHCR and runs `docker compose pull && up -d` on the server over SSH. Migrations run on startup.

One-time setup:
1. A VPS with Ubuntu 24.04 and your SSH key (e.g. a DigitalOcean droplet, 1 GB RAM).
2. `ssh root@SERVER 'bash -s' < deploy/bootstrap.sh`: Docker, user `deploy`, swap, firewall.
3. `scp .env config.toml deploy@SERVER:airalert-bot/`
4. A key for GitHub Actions: `ssh-keygen -t ed25519 -N "" -f ~/.ssh/airalert_deploy`, then append `~/.ssh/airalert_deploy.pub` to `/home/deploy/.ssh/authorized_keys` on the server.
5. Repository → Settings → Secrets and variables → Actions:
   `DEPLOY_SSH_KEY` (the private key), `DEPLOY_KNOWN_HOSTS` (output of `ssh-keyscan SERVER`), `DEPLOY_HOST`, `DEPLOY_USER` (`deploy`).
   Optional variable `DEPLOY_DIR` (default `airalert-bot` in the user's home).

Release notes: add a `Note` to `bot/whats_new.py`, and after the deploy the bot posts it to the group once.

Useful on the server: `cd airalert-bot && docker compose logs -f --tail 100`, `docker compose restart`.
Only one copy of the bot may run with the same token: stop the local one first.
