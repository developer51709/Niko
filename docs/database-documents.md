# The JSON document API

`database.documents` is the storage API new code uses instead of SQL. Call
sites pass plain dictionaries and never learn which backend answered:

```python
documents = cxn.documents("follows")
await documents.write({...})                       # create or replace one document
await documents.read({"guild_id": 42})             # list documents
await documents.read_one({"guild_id": 42})         # one document, or None
await documents.update(key, {"$set": {...}})       # partial edit
await documents.delete(key)                        # returns the deleted count
await documents.count({"guild_id": 42})
```

`read`/`read_one` accept `projection`, `sort`, `limit` and `skip` like a Mongo
collection. `write` takes the whole document; `key=` names the field to use as
the id when the document has no `_id`.

- **MongoDB** stores documents natively.
- **SQLite** serves the same table through generated SQL, so the legacy SQL
  call sites and the document API see one dataset while call sites migrate.
  `_id` is MongoDB's key and is not stored there.

The store knows each collection's key and JSON columns from `PRIMARY_KEYS` and
`JSON_COLUMNS` in `src/database/__init__.py`.

## Assumptions the compatibility layer relies on

These are what make documents written by the old SQL translator keep working.
Anything a collection violates shows up in the audit below.

1. **A collection's natural key is declared.** `PRIMARY_KEYS` maps a collection
   to one column or a tuple of columns. Undeclared collections fall back to a
   heuristic (`guild_id` + `user_id`, then `user_id`, `id`, `guild_id`), which
   is not guaranteed to match how the collection is read.
2. **`_id` is the key.** For a single-column key the SQL layer stored
   `_id = value` exactly as it was given (an int for Discord IDs). For a
   composite key it stored `"_".join(str(part) for part in key)`.
3. **Keyed reads tolerate int/text drift.** A single-column keyed lookup
   filters `_id in [value, str(value)]` (or the numeric form of a digit string),
   so a row keyed `123` and one keyed `"123"` are both found without a
   collection scan. Composite lookups use the joined string exactly.
4. **Partial-key filters stay on columns.** Filtering `{"guild_id": 42}` on a
   composite-key collection does not touch `_id`; it matches the stored
   columns, so a document that carries its key only inside `_id` is invisible
   to that query.
5. **Primary-key columns are stored on the document.** When one is absent, read
   restores it from `_id` by splitting on `_` and coercing digits to `int`.
   That assumes composite values contain no underscore of their own (a username
   like `some_user` breaks the split, and the field stays missing).
6. **JSON columns may be text or native.** The legacy writer stored every
   list/dict as `json.dumps` text, so reads parse `JSON_COLUMNS` text and leave
   native values alone. Writes store native values; both remain readable by the
   SQL surface (which only parses strings).
7. **A write replaces the document it recognises.** `write` looks for an
   existing row by its key columns first, then by `_id`, and replaces it in
   place, keeping its existing `_id`. Only when nothing matches does it compute
   the `_id` from the key. This is what stops a migrated call site creating a
   second row for a guild that already has one under a text `_id`. When one key
   has several documents, the one whose `_id` is the collection's canonical key
   is chosen every time, so a save cannot alternate between them; the duplicate
   itself is data to merge (see below).
8. **Changing a key changes `_id`.** An update whose `$set` touches a key column
   writes the new document under the new `_id` and then removes the old one.
   The legacy SQL path left `_id` stale, which made renamed rows unfindable.
   A crash between the two steps can leave both documents for a moment; it
   never loses one.
9. **Timestamps keep the SQL shape.** `datetime` values are stored as
   `"%Y-%m-%d %H:%M:%S"` and dates as ISO strings, matching `datetime('now')`,
   so existing readers keep parsing them.
10. **Filters are a small, declared subset.** On SQLite: equality, `None`,
    `$in`/`$nin`/`$ne`, `$gt`/`$gte`/`$lt`/`$lte` and `$or`. Anything else
    raises rather than being ignored, and `_id` filters are refused because
    SQLite has no such column. On MongoDB filters pass through to the driver.

## Auditing a database before migrating more call sites

`scripts/audit_documents.py` is read-only (`ping`, `list_collection_names`,
`find`) and reports the documents a keyed document call would not find:

- **unreachable-by-key** — stores its key columns, but a keyed lookup's `_id`
  filter does not match the stored `_id` (an ObjectId, or a hand-written id).
- **missing-key-fields** — does not store one of its key columns.
- **duplicate-key** — several documents answer the same keyed lookup, so a
  write updates one and leaves the rest stale.
- **unparsable-json-column** — a JSON column is text that is not valid JSON, so
  readers get a raw string where they expect a list or object.
- **undeclared-key** — the collection has documents but no `PRIMARY_KEYS` entry.

```bash
MONGODB_URL='mongodb://…' MONGODB_DATABASE=discord_bot \
    python3 scripts/audit_documents.py

# The music and error-report stores are sibling databases.
python3 scripts/audit_documents.py --database discord_bot_music

# A quick look, at most 50k documents per collection (the report says it was capped).
python3 scripts/audit_documents.py --limit 50000
```

Exit status is `0` when there are no errors, `1` when there are, and `2` when
it could not run. It does not judge business meaning, does not inspect named
databases unless one is passed with `--database`, and does not write anything —
so it is safe to run against production.

A migration of one collection is finished when the audit reports no errors for
it and the affected cogs/services pass their tests on both backends.

## Repairing what the audit finds

`scripts/repair_documents.py` fixes the two shapes that need a write. It is a
dry run unless `--apply` is given; with `--apply` it dumps every document it is
about to change to `data/repair-backups/` (or `--backup PATH`) first.

```bash
MONGODB_URL='mongodb://…' MONGODB_DATABASE=discord_bot \
    python3 scripts/repair_documents.py            # print the plan

python3 scripts/repair_documents.py --apply        # write, after the backup
```

- **duplicate keys** are merged into the document whose `_id` is the
  collection's canonical key. That document's fields win; fields only the
  others had are added, then the extras are removed. A merged
  `moderation_config` therefore keeps the migrated `data` blob *and* the live
  flat keys; the loader parses the blob and lets the flat keys win.
- **documents missing their key** (old `warns`/`mutes` rows stored with an auto
  ObjectId `_id`) are given a fresh 48-bit case id and re-keyed under it. The
  new document is written before the old one is removed, so an interrupted run
  duplicates a case for a moment instead of losing it. `--rekey` changes the
  collections this applies to (default `warns mutes`).
- **documents stored under the wrong `_id`** carry their key columns but not
  the `_id` those columns map to, so a keyed lookup misses them — for example a
  `music_shared_playlist_editors` row written before that collection had a
  declared key, keyed on its `user_id` instead of
  `playlist_id_user_id`. They are re-keyed under the canonical `_id`; a
  document that belongs to a duplicate group is left to the merge instead, so
  the two passes cannot insert over each other.

Two writers were also fixed so the audit stays clean afterwards:

- moderation config saves go through `documents.write`, so they replace the
  guild's existing document instead of creating a text-keyed twin;
- a mute record is stored with a case id and `_id` equal to it, re-keying a
  legacy ObjectId document once on the next mute.

After applying, run the audit again: a collection is only cleared when it
reports no errors for that collection.

## Current collection notes

The audit's `undeclared-key` warnings are informational. `abuse_strikes`,
`proxy_workers` and `verification_challenges` are declared in `PRIMARY_KEYS`
because their `_id` is a real key; `guild_privacy` has no references in the
code base, so its documents are left alone until something reads them.
