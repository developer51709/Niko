# Maintenance Guide

## Updating the Bot

When the install has the `niko` command, let it pull and reload in one step:

```bash
niko update
```

It runs `git pull --ff-only`, then asks the supervisor to reload the checkout.
The bot restarts in place and keeps its listening socket, so the site keeps
answering; `niko update --no-pull` reloads code that is already in place. See
[updates.md](updates.md).

A pull that changes `requirements.txt` still needs the dependencies installed
(`pip install -r requirements.txt`, or `.venv/bin/pip` in a virtual
environment) before the restart. `niko service restart` stops and starts the
supervisor; it loads the same code but drops the socket while it does, so use it
for changes the in-place restart cannot apply.

## Backing Up Data
- **JSON Data**: Regularly back up the `data/` folder.

## Cog layout and translated strings

Every cog is a package with the same shape, and translated wording is never kept in Python. It lives in a `locales` folder next to the code, one JSON file per language:

```
src/cogs/social/
    __init__.py
    cog.py
    birthdays.py
    polls.py
    starboard.py
    suggestions.py
    locales/
        en.json
        de.json
        es.json
        fr.json
```

A module that sends text loads its slice of the catalogue:

```python
from utils.i18n import make_flat_msg
from utils.locales import load_locales

MESSAGES = load_locales(__package__, "birthdays")
msg = make_flat_msg(MESSAGES)
...
await ctx.send(msg(ctx, "birthday_saved"))
```

`load_locales` returns `{lang: {key: text}}` for every language in `SUPPORTED_LANGUAGES` and fills a key a translation has not reached from English, so a new English string is never a `KeyError` in another language. Values may be a string or a list of strings (roleplay keeps its sentence variants in lists).

A catalogue only has to exist in English. German, Spanish and French are complete, and the other shipped languages arrive one cog at a time: a cog without `ru.json` answers in English for Russian, and a key missing from a partial file does the same. That is the same rule the website's page catalogues follow. A translation saved on the staging instance reaches the running bot on the next reply — see `utils.locales.refresh_from_disk` — so no restart is needed.

### Namespaces

A cog with one table stores its keys at the root of `en.json` and can call `load_locales(__package__)`. A cog whose modules each keep their own table groups them by module name in the same file per language:

```json
{
  "birthdays": { "saved": "Birthday saved." },
  "polls": { "created": "Poll created." }
}
```

Each module then asks for its own namespace. Several cogs (`fun`, `social`, `utility`, `moderation`, `help`, `voicemaster`) work this way; a namespace is the module's table name, not its file name, so `cogs/help/views.py` owns `ui`, `category_descriptions` and `category_headers`.

### Editing strings

- **Add or change a key**: edit all four files of the cog. `tests/test_cog_locales.py` fails when a language is missing a key, has a different namespace, or stores a different shape (a list where English has a string).
- **Add a language**: add its file to every `locales` folder and extend `SUPPORTED_LANGUAGES` in `src/utils/locales.py`; the tests then require it everywhere.
- **Shared wording**: a utility that is not a cog gets the same treatment by being a package — `src/utils/guild_lockdown/` holds the blacklist lockdown reply in its own `locales/` folder.
- **Music**: the strings live in `cogs/music/locales/`; `src/utils/music/messages.py` only exposes `msg` so the playback helpers do not depend on the command layer.

### Values that are not plain text

Emoji and configured links are substituted by the resolver, so the JSON stays readable and one change reaches every language. `make_flat_msg` accepts a `defaults` map which fills `{name}` tokens before `str.format` runs:

```python
_LEGAL_VALUES = {"privacy": PRIVACY, "important": get_emoji("important")}
msg = make_flat_msg(MESSAGES, _LEGAL_VALUES)
```

Messages that need per-call values take them as keyword arguments (`msg(ctx, "banned", member=member, reason=reason)`), exactly as before.

### Command wording

Command help lines, short descriptions and argument text are catalogue entries too, in a `commands` namespace inside the same four files. Catalogue tables are flat, so a key carries the command path (the same path Discord shows) and the kind of text:

```json
{
  "commands": {
    "slots.help": "play a casino-style 3×3 slot machine 🎰",
    "slots.play.description": "Play a game of slots",
    "slots.play.args.amount": "How many coins to bet",
    "voicemaster.default.limit.help": "Set the default user limit"
  }
}
```

A module reads its cog's table once and hands the decorators strings:

```python
from utils.command_locales import command_texts

CMDS = command_texts(__package__)

@commands.hybrid_command(
    name="slots",
    description=CMDS.text("slots.description"),
    help=CMDS.help("slots"),
)
@app_commands.describe(amount=CMDS.arg("slots", "amount"))
async def slots(...):
    ...
```

- `CMDS.help(key)` serialises all four translations into the `{ 'en': … }` map the help menu reads; `CMDS.text`/`CMDS.arg` give Discord the English wording, since a decorator only takes one string.
- `utils.command_locales` resolves the package from the module (`cogs.economy.commands` finds `cogs.economy/locales`) and reads the key from the live command path, so a subcommand's entries sit under its parent's prefix.
- The startup registry (`src/events/startup/writers.py`) writes the whole language map for a command's description and for each documented argument into `data/commands.json`, which is what `/api/commands` and the website's commands page render in the visitor's language.
- Commands that declare no text at all (a docstring only, or nothing) stay plain English in Python; give them a `commands` entry and a `help=` when you touch them.

Adding a command means adding its keys to all four files, exactly like any other string. `tests/test_cog_locales.py` checks the catalogues; `CMDS.help`/`CMDS.text` return an empty string for a key that does not exist, so a missing entry shows up as an empty line rather than a crash.

### Localised commands inside Discord

Discord only localises a slash command's name, description and option descriptions when the bulk-overwrite payload carries `name_localizations` and `description_localizations`. `src/utils/command_localization.py` adds both from the catalogue, so nothing extra is needed when declaring a command:

- `apply_command_localizations()` runs before every sync (startup in `src/events/startup/sync.py`, and the owner `sync` command) and extends each top-level command's `to_dict` output. Subcommands and options are localised recursively from their `commands` keys, so one pass covers the whole tree.
- `commands.<path>.description` becomes the English description (and its `de`/`es` translations become the localised ones), while `commands.<path>.args.<param>` becomes the option description. That also replaces discord.py's empty `…` placeholder for options declared without `@app_commands.describe`.
- Add `commands.<path>.name` only when the display name should change per language; context menus need it because Discord gives them no description at all (see the six menus such as `Translate` and `Roleplay`).
- Because the payload now carries the translations, the startup fingerprint sees translation-only edits and syncs them instead of skipping as "no command changes".

### What still lives in Python

A cog whose *replies* are still English-only keeps that text in Python — `casino`, `notifier` and `onboarding` at the time of writing, plus `staff` by design. Their command wording is catalogued already; moving their replies is the same steps as above: add the namespace to `locales/{en,de,es}.json`, load it in the module that owns the text, and replace the literals with `msg(ctx, key)` calls.

## Discord API proxy workers

`proxy-worker/` is an optional Cloudflare Worker that relays Discord REST requests from Cloudflare's Worker egress instead of the bot host's shared IP. It deploys the same way as `nsfw-api/`: Cloudflare's Workers Builds Git integration can build the folder on every push, or run `wrangler deploy` from `proxy-worker/`. Create an `AUTH_TOKEN` secret on every worker and set the same value as `PROXY_WORKER_TOKEN` on the bot. Multiple workers may be registered; Niko rotates through them per request.

The owner controls it from **Staff workspace → Discord proxy**. Registering a worker verifies a fresh HMAC challenge and stores the registration in the `proxy_workers` MongoDB collection; the routing switch lives in `proxy_worker_settings`. Registration and routing fail closed without MongoDB, and routing stays off until the owner enables it. Enabling routing sends Discord REST traffic (including dashboard and OAuth calls) through the workers first. A failed or unreachable worker falls through to the next worker, then to the existing direct/Webshare path, so the bot does not lose its normal egress.

The relay only accepts HTTPS `discord.com`/`discordapp.com` API paths. Each request is HMAC-signed with a timestamp and nonce, expires after 60 seconds and cannot be replayed. Worker telemetry is in memory per isolate: 15 minutes of 5-second latency buckets, request and status totals, the latest requests and the latest errors. Request bodies and responses are not stored. Webhook and interaction tokens are redacted from paths before they reach the dashboard feed. Multipart attachment uploads stay on the bot's direct route. Only REST traffic is relayed; the long-lived Discord gateway WebSocket stays on the bot's own connection because a Worker cannot proxy that socket.

## Web requests share the bot's egress

Login and dashboard calls to Discord go through `discord_request` in `src/webapp/discord_api.py`, which sends the bot's own `User-Agent` and, while a Webshare proxy is active, the same proxy discord.py uses. Discord answers every request through Cloudflare, and that edge challenges plain `python-requests` traffic from a datacenter IP — so a mismatch breaks the OAuth token exchange (a POST, so it is challenged first) and dashboard reads while the bot itself keeps answering commands. A Cloudflare interstitial is retried over the bot's active Webshare proxy when one is configured; otherwise the original response is returned to the caller, which reports the real failure instead of a `500`. A response is only treated as a Cloudflare block when Cloudflare's own interstitial proves it: a `cf-mitigated` header, its numeric `error code: 10xx` access denial, or its block/challenge page body. `CF-Ray` and `Server: cloudflare` are present on every Discord response — including plain 200s, Discord's own 429 rate limits, and its JSON API errors — so a status code plus those headers is never a block. Without an interstitial the response is Discord's own answer and is passed through untouched, which keeps a rate limit from being reported as a ban and from moving traffic away from an egress that is working. Cloudflare's status then decides the recovery, because its edge rate limit and its access denial are not the same event. A **429** interstitial (`Error 1015`, the `cf-error-details` rate-limit page) is a throttle: it is what the first REST calls after a restart look like, Discord answers the same call over the Webshare egress a second later, and the instance keeps its own route and its own gateway — the proxy manager owns that recovery. A **403/503** interstitial (a `cf-mitigated` challenge or an `error code: 10xx` access denial) is a real block, and that is what arms the proxy rotation. The startup and recovery probes present the bot's own identity for the same reason — `discord.py`'s `User-Agent`, and the proxy discord.py is egressing through when one is active — because Cloudflare challenges a bare `python-requests` client from a datacenter IP, which would report a block the bot itself never sees.

Under the supervisor's split layout the dashboard has no bot object, so `discord_request` cannot borrow that client in-process. It posts the call to the bot child instead (`POST /api/internal/discord`, loopback only, authenticated with the supervisor's per-run `NIKO_RELAY_TOKEN` (minted for this hop, not the `NIKO_INTERNAL_TOKEN` that also opens updates and the database child)), and the bot child makes it with the same `User-Agent`, the same Webshare proxy and the same proxy-worker routing its own REST calls use. That is what keeps OAuth sign-in, session refresh and membership reads working on a host whose own address is banned — the browser never has a Discord request made on its behalf from the dashboard child. If the bot child is not serving, the dashboard reports the relay failure as an unreachable Discord rather than retrying from the banned address.

Inside the bot child, one family of calls needed its own handling: webhook executions. discord.py applies `http.proxy` in `HTTPClient.request`, but its webhook adapter takes the raw aiohttp session and passes `proxy=None`, so the logging cog's entries — and every other webhook send — left on the host's own address while everything else was proxied. They came back as Cloudflare's `Error 1015` page (`429`), filled the console with that HTML, and made the proxy manager rotate to a fresh proxy for a limit it had just failed to avoid. The session hook in `src/utils/proxies/manager.py` now gives a Discord API request that carries no proxy of its own the armed one, so webhooks travel with the bot's egress too. Only `discord.com`/`discordapp.com` API paths are filled in: CDN downloads stay direct so the Webshare allowance is spent on the calls the IP is banned for, and a request that already chose a proxy is never rewritten.

## Guild blacklist lockdown

The feature switch behind a guild blacklist lives in `src/utils/guild_lockdown.py`. Blacklisting a server is a sequence of ordered, independent steps, and each one reports its own outcome to the staff dashboard:

| Step | Dashboard wording | What it does |
|------|-------------------|--------------|
| `database` | Saving to database… | writes the blacklist entry (owned by `src/utils/moderation/manager.py`) |
| `social` | Pausing social notifs… | turns the server-wide notifier switch off, keeping every follow |
| `starboard` | Disabling starboard… | clears the saved starboard channel, keeping threshold, emoji and ignored channels |
| `polls` | Disabling polls… | marks every open poll `locked = 1` so votes are refused and the tally survives |
| `giveaways` | Disabling giveaways… | marks every active giveaway `locked = 1`: no entries, no draw |
| `notification` | Sending blacklist notification… | DMs the guild owner with the reason and the appeal link |

What each feature looked like beforehand is written to the `guild_feature_locks` table, which is what a lifted blacklist replays. Steps never abort each other: a step that fails is reported in the dashboard summary, logged, and the blacklist entry still stands.

The disabled state is held in the database — the cleared `starboard_config.channel_id`, `polls.locked`, `giveaways.locked`, `notifier_config.enabled` — so features stay off across a restart. `ensure_schema` creates the lock table and adds the `locked` columns, and the poll and giveaway cogs repeat the `ALTER TABLE` at startup so a database created before those columns existed is migrated.

Removing a blacklist (or approving an appeal) restores the saved starboard channel, unlocks the polls and giveaways, and retires the lock records. The notifier is the deliberate exception: its lock record is retired without replaying it, because a server turns its own announcements back on in the dashboard's Notifications tab. Blacklisted servers are also skipped by official staff broadcasts in `src/cogs/staff/owner.py`, which reports how many were skipped.

The staff API is `POST /api/staff/guilds/<guild_id>/blacklist` with `{action, reason}`, followed by `POST /api/staff/guilds/<guild_id>/blacklist/lockdown` with `{step}`, which answers `{ok, step, label, status, detail, blacklisted}`. The dashboard calls the lockdown route once per step so progress is visible per feature; the step keys and wording there are a contract with the Python list, held in `web/src/utils/guildBlacklist.ts` and covered by `tests/test_guild_lockdown.py`.

## Discord rate limits and egress

Three mechanisms keep the bot answerable while Discord is limiting it or refusing its egress. All of them log what they did: `Interactions` for an interaction answered in Discord's own request, `InteractionPriority` when the callback bypass is armed, and `ProxyManager` with the reason a proxy was applied (`Discord global rate limit` or `Cloudflare throttle (…)`).

### Discord's own request carries the callback

`src/utils/runtime/interaction_endpoint.py` answers interactions in the body of the request Discord makes to *us*, which takes the three-second callback off the egress path completely: no request has to leave the process to reply. It is armed by the **Interactions Endpoint URL** in the Developer Portal — `https://<public host>/api/discord/interactions`, served by `src/webapp/routes/interaction_routes.py` — together with the application's **Public Key** in `DISCORD_PUBLIC_KEY` (public information; the value is cached in `data/interaction_public_key` once fetched, so an outage that blocks egress does not disarm a running endpoint).

The two ways of receiving interactions are mutually exclusive, so saving that URL *is* the switch: Discord stops sending `INTERACTION_CREATE` over the gateway and POSTs every slash command, component, modal and autocomplete to the endpoint instead (`discord.py` logs its own warning about that at login). Clearing the URL in the portal returns delivery to the gateway, and until then the route is the only path an interaction can take, so the endpoint has to stay publicly reachable.

The route verifies Discord's Ed25519 signature — `X-Signature-Ed25519` over `X-Signature-Timestamp` plus the raw body — and answers the type 1 PING that saving the URL triggers with `{"type": 1}`. That handshake is inbound only, so the switch can be flipped while the host's IP is blocked by Cloudflare. `discord.py` always builds a callback as an outbound REST call, so the single function that does that (`AsyncWebhookAdapter.create_interaction_response`) is wrapped while an HTTP interaction is being handled: the body it would have sent is mirrored into the response, and the library is handed the callback response Discord would have returned. Nothing else changes — followups, `original_response()` edits and deletes still go out over REST through the proxy and the priority bypass above.

Two details of the mirrored callback are worth knowing. A view sent with it still dispatches: a component callback that updates its message (a paginator arrow, a panel button) reports the id of the message it edits, and a callback that posts a *new* message is stored without a message id — the same fallback `discord.py` already uses for persistent views, and one its buttons survive because their `custom_id` is generated per instance. And a handler that answers without deferring keeps exactly the one outbound request it had before: `discord.py`'s `Context.send` asks for the original response after the callback so it can return the real message, so that GET replaces the callback POST rather than adding to it. Deferring first, as the slower commands already do, turns that into the followup they were making anyway.

The answer has to be inside Discord's three seconds, so the wait for a handler is capped at 2.0s by default and the rest of the window is the round trip to Discord. `DISCORD_INTERACTION_BUDGET_SECONDS` tunes that wait (at most 3.0s). A handler that misses the budget is acknowledged with Discord's documented empty `202` and its own callback request then goes out over REST as before, which `Interactions` logs with the interaction id; every such line is the one symptom worth investigating.

### Interaction callbacks never queue behind a global limit

Discord does not count the interaction endpoints against the application's global rate limit — `POST /interactions/{id}/{token}/callback`, plus the interaction webhook routes behind followups, original-response edits and deletes — and an interaction has to be answered within three seconds. `discord.py` nevertheless parks *every* request behind `HTTPClient._global_over` while a global 429 is being slept off, which is why a global limit hit elsewhere used to make menus and slash commands feel dead.

`src/utils/runtime/interaction_priority.py` wraps the client's `HTTPClient.request` and marks the request in flight when it is one of those routes, so the global gate steps aside for exactly them and every other request keeps waiting. The bypass lasts for one request: a panel post into a channel from the same handler is an ordinary channel write and still queues. With the interactions endpoint below armed, a first callback does not even reach the client — the bypass still covers the followup and edit routes, and every deployment that still receives interactions over the gateway.

Handlers already reply through the callback. For an interaction-based context, `discord.py`'s `Context.send`/`reply`/`defer` use the interaction response and then the interaction followup, so the 62 hybrid commands (slash + prefix), every app command and every component handler answer over the callback route; only a prefix-invoked command — which has no interaction at all — falls back to a channel message. Posting a *new* message into a channel (ticket panel, rules panel, role menu) is deliberately a channel write, because a panel has to live in the channel rather than in an ephemeral response.

### A limited IP moves egress to Webshare

`src/utils/proxies/manager.py` arms the Webshare proxy when the bot's own egress is limited, and disables it again once a tiny unproxied probe shows the direct IP is answering. A limit is recognised from every signal Discord leaves behind, because relying on one of them is what let a global limit pass unnoticed:

| Signal | Where it appears |
|--------|------------------|
| `X-RateLimit-Scope: global` | 429 header (current) |
| `X-RateLimit-Global: true` | 429 header (older) |
| `"global": true` | 429 body — the only signal `discord.py` itself reads |

A Cloudflare `Error 1015` throttle is the same recovery, because a different egress IP clears it too, so it arms or rotates the proxy as well. A plain Discord 429 arrives through Cloudflare as well, so only Cloudflare's own page or its `cf-mitigated` header counts as a throttle.

While a proxy is already active, another limit rotates to a different proxy instead of reusing the IP that is being limited — spaced out to one rotation per limit burst, since rotating on every 429 in the same burst only burns through the proxy list. That spacing does not apply to a proxy Cloudflare is refusing: an `Error 1015` follows that proxy's own IP, so the endpoint is recorded as blocked and rotation moves off it immediately, however recently it was armed. Rotation then only ever picks a proxy that is not on that blocked list, which is what stops the manager landing back on an IP Cloudflare has just refused — the earlier behaviour picked at random over the whole Webshare list, so a banned proxy kept reappearing and every burst re-tried the same block. How long an endpoint stays out depends on why it was refused, because a rate limit and a dead proxy are not the same outage. A Cloudflare `1015` is temporary — its page says discord.com "has banned you temporarily" — so that proxy is parked for `PROXY_THROTTLE_TTL_SECONDS` (5 minutes) and comes back by itself; parking it for an hour instead spent all ten endpoints of the plan within a minute of startup and left the bot with no egress long after the limit had lifted. A proxy that cannot be connected to at all is dead rather than limited and stays out for `PROXY_BAN_TTL_SECONDS` (an hour). Both are stored as an absolute expiry, so each endpoint carries its own window across restarts. When every proxy the plan offers is parked the manager logs that once and keeps the current egress instead of cycling through blocked endpoints, and `enable()` will not arm a proxy that is already parked. A plain Discord 429 does not block anything: that limit follows the token, not the IP, so it only rotates.

The blocked list is also written to `data/proxy_bans.json` (gitignored, like the rest of `data/`), because the supervisor restarts the bot child when a blocked login ends it: an in-memory record made every restart begin from scratch and pick the same IPs Cloudflare had just refused. A start reads the file, drops entries older than the ban window, and skips the rest. Entry format is `["address", port, "username", blocked_at]`; a missing or corrupt file is ignored, since it is only a record of what failed.

A blocked login walks the whole list before giving up. `login_with_failover` sizes its attempts from the proxies still available (`1 + len(unbanned)`, floored at `LOGIN_ATTEMPTS`, capped at `LOGIN_ATTEMPTS_MAX = 12`), retiring the proxy that was refused on each retry, so one start finds out whether any Webshare address can log in instead of spending two attempts and letting the supervisor restart into the same pair. If the whole pool is refused the manager logs `Every Webshare proxy (N) is Cloudflare-blocked — not arming one`, and that is the actionable signal: no rotation can rescue a plan whose addresses Discord's edge is refusing.

A block is only charged to the proxy that actually carried the request. CDN downloads and other direct calls stay on the host's own IP, so a Cloudflare block on one of those is not evidence about the armed proxy and leaves rotation alone. The 10-minute recovery probe still returns the bot to the direct IP once that works.

A block is only charged to the proxy whose address Cloudflare refused, and the manager establishes that address instead of assuming it. Cloudflare's interstitial usually prints it (`Your IP: …`), and it is quoted back in the reason — `Cloudflare throttle (cf-error-details, egress 64.137.96.74)`. Discord's block pages do not always carry that footer, so when they do not the proxy is asked directly: `_probe_egress` makes one request to `EGRESS_PROBE_URL` (`checkip.amazonaws.com`, plain text) through the same proxy and gets the address the request actually arrived from. Three outcomes:

| Egress check | What it means | Effect |
|---|---|---|
| Answers with the proxy's own address | the request left through the proxy and Cloudflare refused that IP | the proxy is blocked for the ban window, with `(egress confirmed …)` in the log |
| Answers with any other address | the request never left through the proxy | the proxy stays in rotation, the mismatch is logged, and a blocked login fails fast because another proxy cannot fix someone else's block |
| No answer | no verdict (the proxy could not be asked) | the request moves off that proxy but it is not blacklisted — a guess must not spend a clean endpoint |

The refused address is therefore never assumed to be whatever proxy happened to be armed, which is how a plan-wide Cloudflare refusal previously looked identical to individual proxies being banned. Transport failures follow the same rule: failing to *connect* to the proxy (`ClientProxyConnectionError`, `ClientHttpProxyError`) retires it, while a read timeout or a dropped response only moves the request to another proxy — a slow answer is not proof the endpoint is blocked.

Login is the one Discord call the request hook cannot watch, because `discord.py` builds its aiohttp session inside `login()`. That is the call a Cloudflare `Error 1015` on a shared hosting IP answers first, so `utils.proxies.manager.login_with_failover` reads the block from the login exception itself (`response` status plus the interstitial body), arms or rotates the proxy, releases the failed attempt's session, and retries in the same process. Without it the child died on the blocked login before any proxy could be armed and the supervisor restarted it into the identical block. Only a throttle moves egress — a rejected token or a plain Discord JSON error is re-raised, because another IP cannot fix it. The WebShare list is prefetched before login rather than after, so the first failover needs no Webshare API round-trip.

A login that still fails after those retries is reported to the supervisor as `readiness failed` with the reason (the Cloudflare signature, not the block page) so the dashboard names the incident. The supervisor then backs off much further for a child that never reached ready — see **Restart policy** in `docs/supervisor-part-1.md` — instead of restarting every 30 seconds.

## Monitoring
- Check the console logs for errors.
- Run `python3 src/supervisor.py` under a process manager like PM2 or systemd (if not on Replit); the supervisor keeps the bot and dashboard children alive and restarts them after a crash.
- On Replit, use the "Workflows" or "Logs" tab to monitor status.

## Troubleshooting
- **Rate Limits**: If the bot is being rate-limited by Discord, check if you are performing too many actions (like webhook creations) in a short period. Commands and buttons still answer during a global limit — see **Discord rate limits and egress** — so a menu that does not respond is not a rate-limit symptom.
- **Dependency Issues**: Run `pip install --upgrade -r requirements.txt` to ensure all libraries are up to date.
