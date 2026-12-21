<div align="center">

<h1 align="center">Niko</h1>

**The warm, capable Discord companion for communities that care.**

Moderation, music, progression, tickets, social feeds, and AI — in one polished Discord experience with a full web dashboard.

<p>
  <a href="https://discord.com/oauth2/authorize?client_id=1520558530472448170"><img src="docs/assets/readme/btn-add.svg" alt="Add to Discord" height="42" /></a>
  <a href="https://nikobot.cc/dashboard"><img src="docs/assets/readme/btn-dashboard.svg" alt="Dashboard" height="42" /></a>
  <a href="https://nikobot.cc/discord"><img src="docs/assets/readme/btn-support.svg" alt="Support server" height="42" /></a>
  <a href="https://nikobot.cc/docs"><img src="docs/assets/readme/btn-docs.svg" alt="Documentation" height="42" /></a>
  <a href="https://nikobot.cc/changelog"><img src="docs/assets/readme/btn-changelog.svg" alt="Changelog" height="42" /></a>
</p>

<p>
  <picture><img src="docs/assets/readme/badge-python.svg" alt="Runtime: Python 3.10+" height="40" /></picture>
  <picture><img src="docs/assets/readme/badge-discordpy.svg" alt="Gateway: discord.py 2.7+" height="40" /></picture>
  <picture><img src="docs/assets/readme/badge-flask.svg" alt="Web API: Flask" height="40" /></picture>
  <picture><img src="docs/assets/readme/badge-react.svg" alt="Dashboard: React 18" height="40" /></picture>
  <picture><img src="docs/assets/readme/badge-vite.svg" alt="Build: Vite 6" height="40" /></picture>
  <picture><img src="docs/assets/readme/badge-selfhosted.svg" alt="Deployment: Self-hosted" height="40" /></picture>
</p>

<picture>
  <img src="https://nikobot.cc/bot/card.svg" alt="Niko's live Discord profile: servers, members, commands, latency, and uptime" width="620" />
</picture>

<sub>Live profile — every figure is read from the running bot when the card loads, not from a stored snapshot.</sub>

</div>

---

## Overview

Niko is a self-hosted Discord bot built for communities that want thoughtful moderation, engaging social features, and a dashboard that actually reflects how their server is doing. It runs under a small supervisor process that owns the public port, the health endpoints, and the update/rollback path; the bot, the Flask API, and the generated React dashboard share one deployment, one database, and one event loop.

The result is a companion that feels native to Discord — fast slash commands, polished Components v2 panels, live profile popouts, and transcripts that look like Discord's own — without giving up the control of self-hosting.

<picture>
  <img src="docs/assets/readme/card-architecture.svg" alt="Self-hosted architecture: one supervisor with database, web, and bot children" width="100%" />
</picture>

> **Quick start:** set `DISCORD_BOT_TOKEN`, run `python src/supervisor.py`, and open the dashboard on port `5000`. Starting `src/bot.py` directly is only a local-debug fallback and prints a warning.

---

## What's inside

<p align="center">
  <picture><img src="docs/assets/readme/card-moderation.svg" alt="Moderation and safety" width="48%" /></picture>
  <picture><img src="docs/assets/readme/card-community.svg" alt="Community and engagement" width="48%" /></picture>
</p>

<p align="center">
  <picture><img src="docs/assets/readme/card-music.svg" alt="Music" width="48%" /></picture>
  <picture><img src="docs/assets/readme/card-ai.svg" alt="AI companion" width="48%" /></picture>
</p>

### Capabilities in detail

- **Moderation and safety** — Kick, ban, mute, tempmute, warn, purge, slowmode, and channel lockdown; AutoMod for spam, invite links, blocked words, mass mentions, join raids, and external-app abuse; premium AI image filtering through fal.ai's NSFW model; moderation logs, case history, and per-server exemption lists.
- **Community and engagement** — Persistent ticket system with Discord-styled HTML transcripts; giveaways with account-age, server-age, role, and booster requirements; polls, suggestions, starboard, custom tags, birthdays, and reminders; custom boost and unboost announcements plus personal booster roles members can style and share; social feed notifications for YouTube, Twitch, X, TikTok, Bluesky, and Reddit.
- **Music** — Lavalink/wavelink playback with queue, loop, shuffle, volume, and seek controls; YouTube, Spotify, and direct URL support; live now-playing cards and Last.fm-powered autoplay.
- **Premium** — Monthly server subscriptions with a white-label OxaPay crypto checkout and four perks: AI image moderation (`fal-ai/imageutils/nsfw`), a custom per-server economy (own currency name and symbol, starting balance, card accent, and lottery channel, separate from the global economy), server backups (roles, channels, permissions, emojis, stickers, icon, Niko settings, custom economy, and moderation records), and early access to new and experimental features (currently the local autoplay music algorithm). Creating and updating backups needs premium, but restoring a backup is always free so an owner can recover after a deletion, nuke, or takeover. Also includes premium gift links on the gift subdomain, owner giveaway links, renewal reminders before a subscription ends, and an owner billing tab.
- **Progression and economy** — Per-message XP, leveling curves, role rewards, and leaderboards; jobs, banking, daily streaks, shops, collectibles, crime, and robbery; weekly lottery and unlockable achievements with server-side image cards; premium servers can also run a separate custom economy with their own currency.
- **AI companion** — OpenAI-compatible chat with per-server, per-user memory; configurable identity and tone per server; image generation, translation, definitions, and AI-assisted error reports.
- **Dashboard and operations** — Discord OAuth dashboard for server settings, activity, and moderation insights; live command directory, documentation, changelog, and public profile cards; staff workspace for team applications, server notes, and owner-only billing; optional Discord REST proxy workers with live latency, errors, and request telemetry; interaction endpoint support and Discord-aware proxy recovery.

---

## Tech stack

| Layer | Technology |
|---|---|
| Bot runtime | Python 3.10+, discord.py 2.7+ |
| Web API | Flask in the `web_child` dashboard process, proxied by the supervisor |
| Dashboard | React 18, TypeScript, Vite 6 |
| Music | Lavalink / wavelink |
| AI | OpenAI-compatible API |
| Storage | MongoDB when configured, with SQLite/JSON fallbacks |
| AI image moderation | fal.ai (`fal-ai/imageutils/nsfw`) |
| Optional Discord egress | Cloudflare Workers (`proxy-worker/`) |

---

## Repository structure

```text
src/
├── supervisor.py           # Main entry point: public port, health, restarts, rollback
├── db_child.py             # Database child: owns the pool and serves a loopback API
├── web_child.py            # Dashboard child: Flask without the gateway (default)
├── bot.py                  # Bot child: gateway lifecycle, cogs, Flask API
├── api_server.py           # Starts the Flask API beside the bot
├── cogs/                   # Feature modules (moderation, economy, music, ...)
│                           #   each cog keeps its strings in locales/{en,de,es,fr,ru,ja,zh,hi}.json
├── webapp/                 # Flask routes, auth, cards, and shared web helpers
├── utils/                  # AI, music, tickets, image rendering, and integrations
├── events/                 # Gateway and startup event handlers
├── config/                 # Bot IDs, links, emojis, and runtime configuration
├── assets/                 # Fonts, badges, and generated emoji art
└── website/dist/           # Generated dashboard build (served by Flask)

web/                        # React + Vite dashboard source
docs/                       # Setup, API, dashboard, maintenance, and legal docs
tests/                      # pytest suite covering bot, API, and rendering behavior
proxy-worker/               # Optional Cloudflare Worker for Discord API egress
scripts/                    # Badge and emoji asset generation helpers
```

`src/website/dist/` is generated output. Edit `web/` and run the build rather than changing files under `dist/` directly.

Translated copy is data, not code: a cog loads its catalogue with `load_locales(__package__, "<table>")` from `src/utils/locales.py`, and English fills any key a translation has not caught up with. See **Cog layout and translated strings** in [docs/maintenance.md](docs/maintenance.md).

---

## Getting started

### Prerequisites

- Python 3.10 or newer
- Node.js 20 or newer
- A Discord application with a bot user and the **Message Content**, **Server Members**, and **Presence** intents enabled

### 1. Install the Python dependencies

```bash
git clone https://github.com/developer51709/Niko.git
cd Niko
python -m venv .venv
source .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install -r requirements.txt
```

### 2. Configure the environment

Copy `env.example` from the repository root to `src/.env` (the bot loads that path) or set the same variables in your hosting dashboard. Every variable has a comment there. `DISCORD_BOT_TOKEN` is required; the dashboard needs OAuth credentials.

| Variable | Required | Purpose |
|---|---|---|
| `DISCORD_BOT_TOKEN` | Yes | Bot token from the Discord Developer Portal |
| `DISCORD_CLIENT_SECRET` | For the dashboard | Enables Discord OAuth login |
| `SESSION_SECRET` | For sign-in | Signs dashboard sessions; blank shows a configuration error after sign-in |
| `DISCORD_CLIENT_ID` | Optional | Defaults to Niko's application ID |
| `PUBLIC_URL` | Optional | Canonical public origin for OAuth and links |
| `PORT` | Optional | Web port, defaults to `5000` |
| `MONGODB_URL` | Optional | MongoDB connection; otherwise local storage is used |
| `MONGODB_DATABASE` | Optional | MongoDB database name |
| `DISCORD_PUBLIC_KEY` | Optional | Enables Discord's interactions endpoint |
| `FAL_KEY` | For premium moderation | fal.ai key for the AutoMod NSFW image filter |
| `OXAPAY_API_KEY` | For payments | OxaPay merchant key for premium and donation checkout |
| `PROXY_WORKER_TOKEN` | Optional | Enables owner-managed Discord API proxy workers |
| `TOPGG_WEBHOOK_TOKEN` | Optional | Enables top.gg vote rewards |

The full list, including Twitch and notification integrations, lives in [`docs/setup.md`](docs/setup.md).

### 3. Build the dashboard

```bash
npm install
npm run build
```

### 4. Run Niko

```bash
python src/supervisor.py
```

The supervisor owns `http://localhost:5000` (or your configured `PORT`) and starts three independent children by default: `src/db_child.py` owns the database pool and serves it over an authenticated loopback API, `src/web_child.py` serves the dashboard and the API surface from `src/website/dist/`, and `src/bot.py` runs the gateway and cogs. It keeps the public port and `/health` up while any child restarts, exposes `/ready` and the status file, and performs the update/rollback path; a dashboard update never interrupts the gateway, and a bot restart never closes the database. Set `NIKO_SPLIT_WEB=0` (or pass `--no-split-web`) to run the old combined single-child layout instead, or `NIKO_SPLIT_DB=0` to keep the pool inside the bot child.

`python src/bot.py` still works as a local-debug fallback, but it bypasses all of the above and therefore prints a warning in the console. Use it only when you deliberately want a single process without the supervisor.

---

## Commands

| Area | Commands |
|---|---|
| Economy | `/balance` `/daily` `/work` `/job` `/shop` `/bank` `/lottery` `/pay` `/crime` `/rob` |
| Leveling | `/leveling rank` `/leveling leaderboard` `/leveling panel` `/leveling config` |
| Music | `/play` `/nowplaying` `/queue` `/skip` `/stop` `/loop` `/shuffle` `/volume` |
| Moderation | `/kick` `/ban` `/warn` `/mute` `/purge` `/automod` `/whitelist` |
| Giveaways | `/giveaway start` `/giveaway end` `/giveaway reroll` `/giveaway list` |
| Tickets | `/ticket panel` `/ticket config` `/close` `/delete` |
| Community | `/poll` `/suggest` `/starboard` `/tag` `/birthday` `/highlight` `/notifier` |
| AI | `@Niko` `/favor` `/memory` `/imagine` `/translate` `/define` |
| Fun | `/hug` `/pat` `/boop` `/meme` `/cat` `/afk` `/snipe` |
| Utility | `/remind` `/serverinfo` `/userinfo` `/avatar` `/prefix` `/language` |
| Admin | `/reload` `/sync` `/emojisync` `/onboarding` `/voicemaster` `/trigger` |

The dashboard's live command directory is the source of truth for the current build.

---

## Documentation

| Guide | What it covers |
|---|---|
| [Setup](docs/setup.md) | Environment variables, first run, and interactions endpoint |
| [API](docs/api.md) | Public and authenticated routes, plus endpoint conventions |
| [Dashboard](docs/dashboard.md) | Dashboard structure and server configuration |
| [Maintenance](docs/maintenance.md) | Updates, backups, and proxy behavior |
| [AI providers](docs/ai-providers.md) | OpenAI-compatible provider configuration |
| [FAQ](docs/faq.md) | Common questions and troubleshooting |
| [Privacy policy](docs/privacy-policy.md) | What Niko stores and how it is used |
| [Terms of service](docs/terms-of-service.md) | Usage terms for the hosted deployment |

Public documentation, release notes, and the command reference are also available at [nikobot.cc](https://nikobot.cc).

---

## Security

Niko takes user privacy seriously. If you believe you have found a vulnerability, please report it privately:

1. Open a private security advisory at [github.com/developer51709/Niko/security/advisories/new](https://github.com/developer51709/Niko/security/advisories/new), or
2. Join the [support server](https://nikobot.cc/discord) and open a **Bug** post in `#community-help` or a private ticket from `#create-a-ticket`.

Include the affected endpoint or page, reproduction steps, and the impact. Please do not include real secrets or other people's private data. Valid reports are rewarded with the **Bug Bounty** role, because every vulnerability fixed is a potential future incident prevented.

The deployment also publishes [`/.well-known/security.txt`](https://nikobot.cc/.well-known/security.txt). Commonly scanned secret paths (`/.env`, `/.aws/credentials`, `dump.sql`, agent configuration files and friends) are watched by the honeypot in [`src/webapp/honeypot/`](src/webapp/honeypot/README.md): every probe is recorded under its source address, answered with a plain 404, and counted by the autoban guard when it is armed. Nothing is ever served from those paths, so there is no fake credential that could be mistaken for a real one.

---

## Development

Run the checks before opening a pull request:

```bash
pytest
npm run typecheck
npm run build
```

Guidelines:

- Keep changes focused and match the existing Python and React conventions.
- Add or update tests when behavior changes.
- Add a JSON file per user-visible release to `web/src/content/changelog/`, named after its slug (for example `premium-terms-and-sales.json`). The folder is the index: no list needs updating. Shape and checks live in `web/src/content/changelog/schema.ts`.
- Rebuild `src/website/dist/` when the frontend changes; do not edit generated assets by hand.
- Never commit tokens, `.env` files, or other credentials.

---

## Credits

Niko is built and maintained by [@itz.nyxen](https://github.com/developer51709), with contributions from the Niko staff and community.

<div align="center">

**Built for communities that care.**

</div>
