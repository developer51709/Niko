# Honeypot probe paths

Niko's deployment serves no secret-bearing files. This package holds the list of
paths credential crawlers ask for — `/.env` and its many variants,
`/.aws/credentials`, `dump.sql`, PHP and YAML application configuration, agent
files such as `.mcp.json` and `CLAUDE.md`, cloud metadata and credential files,
CI definitions, datastore and admin consoles, Laravel debug panels and
WordPress upload handlers, 250 exact paths in all — and nothing else: there are
no fake credentials to publish anymore. Four WordPress trees (`/wp-admin/`,
`/wp-content/`, `/wp-includes/`, `/wp-json/`) are registered as families, because
a crawler uploads a proof file and asks for it back under a guessed directory
with a name that changes every run.

A request to one of these paths is recorded, then answered with a plain `404`.

**Nothing here is a credential, and nothing is served.** The path list exists so
the deployment can recognise a probe, write the hit under the source address,
and let the autoban guard count it. The scanner gets a 404 that looks like every
other miss on the site.

## Why it exists

Niko's deployment was being crawled continuously for secrets. Each scan looked
like this:

```
GET /.env                 404
GET /.env.local           404
GET /.aws/credentials     404
GET .git/config           404
... a hundred more
```

The paths were already 404s; the cost was the noise. Every probe produced an
access-log line and, on a bad day, a hundred of them per scan, pushing the bot's
own output out of the console and the owner's live feed. The honeypot makes the
crawl useful to the owner and quiet in the logs:

- each probe is aggregated in the database under its source address (count,
  first/last hit, last path and host, user agent), so the history survives a
  restart without keeping a request list in the web process;
- one compact line per probing address per minute records that it happened:

  ```
  Honeypot  Decoy probes: 10.12.0.80 is probing the deployment (/.env) — answering 404
  ```

- the owner page can ban an address, and with the autoban guard armed, an
  address that keeps coming back is refused across the site. Bans are stored
  with the hits, and the request guard reads a small active-ban cache rather
  than querying the database on every page view.

The honest channel is unchanged: `/.well-known/security.txt` points at the
GitHub advisory page and the support server.

## How it works

| File | Purpose |
| --- | --- |
| [`__init__.py`](__init__.py) | The watched probes: exact paths (`PATHS` / `paths()`) and families (`PREFIXES` / `prefixes()`). |
| [`easter_eggs.py`](easter_eggs.py) | The terminal animations served from a few guessed host labels. |
| [`nyancat.py`](nyancat.py) | Port of klange/nyancat's terminal renderer: palette, crop and counter. |
| [`nyancat_frames.py`](nyancat_frames.py) | The vendored 12 × 64 × 64 Nyan Cat frames. |
| `../security.py` | Persistent hits, IP bans, autoban settings, and API rate windows. |
| `../routes/honeypot_routes.py` | The owner page's API: hits, bans, and autoban controls. |
| `../routes/security_decoy_routes.py` | Registers the paths, records the hit, answers 404. |

Routes are registered in
[`../routes/security_decoy_routes.py`](../routes/security_decoy_routes.py):

- only paths the deployment genuinely does not serve are registered, so a real
  route or a file in the built site always wins;
- each watched family becomes one `<path:name>` rule under its prefix, so a
  guessed filename in a WordPress tree is recognised without the list carrying
  every name a scanner can invent;
- responses carry `Cache-Control: no-store` and `X-Robots-Tag: noindex,
  nofollow`;
- the hit history lives in MongoDB (or the local JSON fallback), aggregated per
  address, not in the web process's memory;
- the log summary is throttled per `X-Forwarded-For` address, capped at 512
  tracked addresses;
- a crawler that probes from a new address every time (LeakIX's `l9scan`) is
  recognised by its user agent and stored under one grouped key, so the owner
  page shows a single collapsible row per crawler instead of a row per crawl.
  A grouped crawler is never autobanned: the next probe comes from another
  address, so a ban would only hit one request.

## Easter eggs

Several hosts under the public domain the site does not run (`db.`, `read.`,
`cache.`, `nyan.`, `vault.` and `queue.` on `nikobot.cc`) play a short ANSI
animation in the caller's terminal — a nyan cat from the data stores, a rickroll
from the secret store and the queue — followed by a card saying the host is a
decoy. Nothing links to them now that the credential decoys are gone, so they
are reached only by guessing the host label. A crawler that finds one writes
down noise instead of a login prompt.

`nyan.nikobot.cc` (and `nyancat.`) is the exception: it exists only as a joke.
It opens with the intro screen and an animated five-second countdown (the port's
version of upstream's telnet banner, including `press Ctrl+C to stop`), then
plays the animation until the visitor stops it. There is no closing card and no
file behind it; every path on that host plays the animation, even `/.env`.
Ctrl+C closes the request, which ends the server-side generator and frees its
stream slot.

The nyan animation is the real one. [`nyancat_frames.py`](nyancat_frames.py)
vendors the twelve 64×64 frames from
[klange/nyancat](https://github.com/klange/nyancat) (the source of the Debian
`nyancat` package), and [`nyancat.py`](nyancat.py) ports its xterm-256 render
loop: the 40×23 crop of an 80×24 terminal, two spaces per pixel, 90 ms per
frame, and the `You have nyaned for N seconds!` counter. Upstream is a C
program and telnet server; this deployment is pure Python and ships updates as
Python files, so compiling and supervising a binary is not worth it for an
easter egg. The port runs in the same process as the dashboard and API and
draws the same picture. The upstream NCSA/UIUC licence is kept in
[`LICENSE-nyancat.txt`](LICENSE-nyancat.txt).

The host check runs before subdomain routing in
[`../routes/security_decoy_routes.py`](../routes/security_decoy_routes.py), so
the fake hosts win even though the site treats them as unused subdomains. At
most eight animations stream at once; anything past that gets only the closing
card, so a scanner cannot pin a thread per request. Decoy animations finish
after about five seconds with that card; the fun host runs until the client
disconnects. The cursor is hidden while a frame runs and restored at the end.

To watch one locally:

```bash
curl -H 'X-Forwarded-Host: vault.nikobot.cc' http://localhost:5173/
curl -H 'X-Forwarded-Host: nyan.nikobot.cc' http://localhost:5173/
curl -H 'X-Forwarded-Host: cache.nikobot.cc' http://localhost:5173/
```

## Inspecting it

```bash
PYTHONPATH=src python -c "from webapp.honeypot import paths; print('\n'.join(paths()))"
```

To add a path, append it to `PATHS` in [`__init__.py`](__init__.py); a whole
tree the site never serves goes in `PREFIXES` instead. Then run:

```bash
pytest tests/test_security_decoy_routes.py tests/test_honeypot_security.py
```

The tests carry the crawler log the list was last expanded from, so the next
crawl can be compared against what is already watched before anything is added.

## Owner page and bans

The staff workspace's **Honeypot** tab lists the aggregated hits with the source
IP, last path and host, user agent, and first/last timestamps. The owner can ban
an address from there, with an optional reason, and unban it later. A ban is
checked before subdomain routing, so it applies to the website, every API and
auth route, and every subdomain, not just the decoy paths.

The same tab arms the autoban guard. The owner sets how many hits inside a
counting window trigger a ban and how long that ban lasts. Manual bans and
autobans both refuse loopback (`127.0.0.1`, `::1`), private, link-local, and
reserved addresses: those are internal, so banning one would either lock out
the deployment itself or have no effect on the internet. Bans are stored with
the hits; the request guard reads a small active-ban cache and does not query
the database on every page view.

## What it does not do

- It does not serve decoy files, fake credentials, or anything else from a
  watched path: every one is a plain 404.
- It does not cover paths outside the list and the WordPress families. A
  scanner inventing a new filename elsewhere still gets the SPA's 404 (and one
  access-log line).
- It never serves, reads or derives from a real secret.
