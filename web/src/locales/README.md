# Website & dashboard locale catalogues

One folder per page, named after the `Page` value in `web/src/router.ts`:

```
locales/
  shared/        chrome every page renders (navigation)
    en.json
    de.json
    es.json
    fr.json
  status/        the /status page
    en.json
  home/          the landing page
    en.json
  dashboard/     the dashboard, split by sub page
    en.json      the page chrome only
    moderation/  one subfolder per dashboard section
      en.json
    leveling/
      en.json
```

A page with many sub pages keeps only its chrome — title, auth gate, shell,
shared pickers — in the folder's own `en.json`, and gives each sub page a
subfolder with the same `<lang>.json` files. The dashboard and the staff area are
split that way, so the moderation tab's strings are a small file instead of a
1,400-key one. Nothing changes for the code that reads them: the loaders merge
the page file and its subfolders into the one catalogue `useStrings("<page>")`
returns, page file first. That merge is also what the hashes, the `/status`
coverage and the live feed count, so a page still appears as one page.

`en.json` is the source copy and holds every string the page renders itself:
headings, buttons, empty states, error text, form labels, and screen-reader
copy. Add `de.json`, `es.json`, or `fr.json` beside it as that page is
translated; a missing language falls back to English, and a missing key falls
back to the English string, so a half-translated page never shows raw keys.

Long-form content is not catalogue copy and stays where it is authored: doc
articles (`web/src/data/docs`), changelog entries, the legal documents in
`LegalPage.tsx`, and the data-removal policy block. Their page chrome is in the
catalogue; the prose itself is content, like a doc article.

Read strings through `useStrings("<page>")` from `web/src/i18n`:

```tsx
const { t } = useStrings("status");
<h1>{t("title")}</h1>
```

`shared/` is consulted after the page's own catalogue, so a page can word a
shared string its own way without duplicating every navigation label.

## Trying a translation

The owner devtools panel (bottom-left **Dev** button) has a **Site language**
picker on its **Page** tab. It switches the site's language for that browser
only, remembers the choice in `localStorage`, and leaves Discord replies alone —
they keep following each guild's locale.

## Coverage

`/status` counts these catalogues: each language's translated leaf keys against
`en`, summed across every folder present. A page without a folder is not counted,
so the figure only ever describes copy that actually exists. The page line counts
a page as done only when its file covers every key its `en.json` has, so a
translation that stopped halfway stays partial instead of passing for finished.
The scan lives in `src/webapp/status.py`; the manifest the site reads is built in
`src/webapp/locale_feed.py`.

## How the site reads them

`src/webapp/locale_feed.py` scans the files in this checkout and publishes them
as a manifest. The browser reads it at startup, so the language picker shows the
languages present and each page fetches only the catalogue whose hash it has not
seen yet. Nothing is pulled from another instance.

Two endpoints serve it, both from this deployment:

| Endpoint | Who reads it | What it returns |
| --- | --- | --- |
| `/api/locales/index.json` | the browser | the manifest: languages, pages, bot catalogues, and a hash per file |
| `/api/locales/<page>/<lang>.json` | the browser | one page catalogue, with an `ETag` |

## Bot wording without a restart

The bot keeps its strings next to each cog (`src/cogs/<name>/locales`,
`src/utils/<name>/locales`) and `utils/locales.py` caches them. The tables
`load_locales()` returns re-read a file when its mtime changes, so a catalogue
edited in place is used by the next reply — no reload, no restart. A file watcher
(`locale_feed.start_sync_loop()`) checks every 15 seconds.

Command descriptions registered with Discord at startup are the exception: those
need a command re-sync, which is a different mechanism.

Dashboard routes have folders too, under their own page ids: `dashboard`,
`staff`, `staff-email`, `staff-email-reports`, `billing`, `gift`, `transcript`,
`application`, `appeal`, `email-report`, `team-application`. Record routes
(`docs-detail`, `team-member`, `changelog-detail`) have none: their title comes
from the record the server rendered.
