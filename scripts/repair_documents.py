#!/usr/bin/env python3
"""One-time repairs for the findings ``scripts/audit_documents.py`` reports.

Two shapes need a write, and nothing here writes unless ``--apply`` is given:

* **duplicate keys** — several documents answer the same keyed lookup.  The
  moderation config has one document keyed with an int ``_id`` (migrated from
  the SQLite table, settings in a ``data`` blob) and one keyed with a text
  ``_id`` (every save since, settings flat).  They are merged into the document
  whose ``_id`` is the collection's canonical key; fields only the others had
  are kept, then the extras are removed.
* **missing key fields** — a document does not store its declared key column,
  because an older writer let MongoDB assign an ObjectId ``_id`` (old warn and
  mute rows).  It is given a fresh case id and re-keyed under it, so ``id``
  lookups reach it.  The new document is written before the old one is removed.
* **an ``_id`` that does not match the key** — the document stores its key
  columns, but the ``_id`` is not what they map to (a collaborative-playlist
  editor saved before that collection had a declared key, keyed on its
  ``user_id``).  A keyed lookup filters the canonical ``_id`` and misses it, so
  it is re-keyed under the canonical id.  A document in a duplicate group is
  skipped here: the merge above already writes it under the canonical ``_id``.
  The new document is written before the old one is removed.

With ``--apply`` every document that is about to change is dumped to a JSON
backup first (BSON extended JSON when ``bson`` is installed), and the path is
printed.  Use ``--backup`` to choose it.

Usage::

    MONGODB_URL='mongodb://…' MONGODB_DATABASE=discord_bot \
        python3 scripts/repair_documents.py                      # dry run

    python3 scripts/repair_documents.py --apply                   # write

    # Only re-key the collections named (the default is warns and mutes).
    python3 scripts/repair_documents.py --rekey warns

Exit status: 0 completed (with or without plans), 2 could not run.
"""

from __future__ import annotations

import argparse
import json
import os
import secrets
import sys
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

SRC = Path(__file__).resolve().parents[1] / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from database import PRIMARY_KEYS  # noqa: E402
from database import (  # noqa: E402
    document_id,
    document_natural_key,
    primary_key_filter,
)

#: Collections re-keyed by default: their documents are cases, not settings.
DEFAULT_REKEY = ("warns", "mutes")

#: How many ids to show per collection before truncating the list.
MAX_EXAMPLES = 5


@dataclass
class MergePlan:
    """Several documents for one key, merged into the canonical one."""

    collection: str
    canonical_id: Any
    document: dict
    remove_ids: list
    originals: list = field(default_factory=list, repr=False)


@dataclass
class RekeyPlan:
    """One document moved under the case id it should have had."""

    collection: str
    old_id: Any
    new_id: Any
    document: dict
    original: dict = field(default_factory=dict, repr=False)


def _signature(collection: str, document: dict) -> str | None:
    key = document_natural_key(collection, document)
    if key is None:
        return None
    return json.dumps(
        primary_key_filter(collection, key), sort_keys=True, default=str
    )


def plan_merges(collection: str, documents: list[dict]) -> list[MergePlan]:
    """Merge plans for documents that answer the same keyed lookup."""
    groups: dict[str, list[dict]] = {}
    for document in documents:
        signature = _signature(collection, document)
        if signature is not None:
            groups.setdefault(signature, []).append(document)

    plans: list[MergePlan] = []
    for group in groups.values():
        if len(group) < 2:
            continue
        canonical_id = document_id(collection, group[0])
        if canonical_id is None:
            continue
        preferred = next(
            (item for item in group if item.get("_id") == canonical_id), group[0]
        )
        merged = {key: value for key, value in preferred.items() if key != "_id"}
        for item in group:
            for key, value in item.items():
                if key != "_id":
                    merged.setdefault(key, value)
        plans.append(
            MergePlan(
                collection=collection,
                canonical_id=canonical_id,
                document=merged,
                remove_ids=[
                    item.get("_id") for item in group if item.get("_id") != canonical_id
                ],
                originals=[dict(item) for item in group],
            )
        )
    return plans


def plan_rekeys_to_key(collection: str, documents: list[dict]) -> list[RekeyPlan]:
    """Plans for documents whose key is right but whose ``_id`` is not.

    Only documents that answer one keyed lookup are included: a group of
    duplicates is merged under the canonical ``_id`` instead, and re-keying one
    of its members here would insert over the merged document.
    """
    counts: dict[str, int] = {}
    for document in documents:
        signature = _signature(collection, document)
        if signature is not None:
            counts[signature] = counts.get(signature, 0) + 1

    plans: list[RekeyPlan] = []
    for document in documents:
        signature = _signature(collection, document)
        if signature is None or counts[signature] > 1:
            continue
        canonical_id = document_id(collection, document)
        if canonical_id is None or str(document.get("_id")) == str(canonical_id):
            continue
        plans.append(
            RekeyPlan(
                collection=collection,
                old_id=document.get("_id"),
                new_id=canonical_id,
                document={key: value for key, value in document.items() if key != "_id"},
                original=dict(document),
            )
        )
    return plans


def plan_rekeys(
    collection: str, documents: list[dict], new_id: Callable[[], Any]
) -> list[RekeyPlan]:
    """Plans for documents that do not store their single declared key."""
    declared = PRIMARY_KEYS.get(collection)
    if not isinstance(declared, str):
        return []
    plans: list[RekeyPlan] = []
    for document in documents:
        if document.get(declared) is not None:
            continue
        value = new_id()
        body = {key: item for key, item in document.items() if key != "_id"}
        body[declared] = value
        plans.append(
            RekeyPlan(
                collection=collection,
                old_id=document.get("_id"),
                new_id=value,
                document=body,
                original=dict(document),
            )
        )
    return plans


def _id_generator(used: set) -> Callable[[], int]:
    """Case ids in the same 48-bit shape ``add_warning`` uses."""

    def next_id() -> int:
        while True:
            value = secrets.randbits(48) or 1
            if value not in used:
                used.add(value)
                return value

    return next_id


def apply_merge(collection, plan: MergePlan) -> None:
    """Write the merged document, then drop the duplicates it replaces."""
    collection.replace_one(
        {"_id": plan.canonical_id}, plan.document, upsert=True
    )
    if plan.remove_ids:
        collection.delete_many({"_id": {"$in": plan.remove_ids}})


def apply_rekey(collection, plan: RekeyPlan) -> None:
    """Write the re-keyed document first, so a failure never loses the case."""
    collection.insert_one({**plan.document, "_id": plan.new_id})
    collection.delete_one({"_id": plan.old_id})


def collect_merges(database) -> list[MergePlan]:
    """Find duplicate-key groups in one database without loading it all."""
    plans: list[MergePlan] = []
    names = sorted(
        name
        for name in database.list_collection_names()
        if not name.startswith("system.") and PRIMARY_KEYS.get(name) is not None
    )
    for name in names:
        declared = PRIMARY_KEYS[name]
        columns = declared if isinstance(declared, tuple) else (declared,)
        projection = {column: 1 for column in columns}
        groups: dict[str, list] = {}
        for document in database[name].find({}, projection, batch_size=1000):
            signature = _signature(name, document)
            if signature is not None:
                groups.setdefault(signature, []).append(document.get("_id"))
        for ids in groups.values():
            if len(ids) < 2:
                continue
            documents = list(database[name].find({"_id": {"$in": ids}}))
            plans.extend(plan_merges(name, documents))
    return plans


def collect_key_rekeys(database) -> list[RekeyPlan]:
    """Find documents stored under an ``_id`` their key columns do not map to."""
    plans: list[RekeyPlan] = []
    for name in sorted(
        name
        for name in database.list_collection_names()
        if not name.startswith("system.") and PRIMARY_KEYS.get(name) is not None
    ):
        plans.extend(plan_rekeys_to_key(name, list(database[name].find({}))))
    return plans


def collect_rekeys(database, names) -> list[RekeyPlan]:
    """Find documents in ``names`` that lack their declared key."""
    plans: list[RekeyPlan] = []
    for name in names:
        declared = PRIMARY_KEYS.get(name)
        if not isinstance(declared, str):
            print(
                f"warning: {name} has no single declared key; skipping",
                file=sys.stderr,
            )
            continue
        documents = list(database[name].find({}))
        used = {
            document.get(declared)
            for document in documents
            if document.get(declared) is not None
        }
        plans.extend(plan_rekeys(name, documents, _id_generator(used)))
    return plans


def write_backup(path: Path, database: str, merges, rekeys) -> Path:
    """Dump every document about to change, before it changes."""
    payload = {
        "database": database,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "documents": [
            {"collection": plan.collection, "documents": plan.originals}
            for plan in merges
        ]
        + [
            {"collection": plan.collection, "documents": [plan.original]}
            for plan in rekeys
        ],
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        from bson.json_util import dumps as bson_dumps

        text = bson_dumps(payload, indent=2)
    except ImportError:
        text = json.dumps(payload, indent=2, default=str)
    path.write_text(text, encoding="utf-8")
    return path


def render(database: str, merges, key_rekeys, missing_rekeys) -> str:
    lines = []
    for plan in merges:
        merged = ", ".join(sorted(plan.document)[:6])
        lines.append(
            f"  {plan.collection}: merge into _id {plan.canonical_id!r}, "
            f"remove {plan.remove_ids} (fields: {merged}…)"
        )
    for plan in key_rekeys:
        lines.append(
            f"  {plan.collection}: re-key _id {plan.old_id!r} → {plan.new_id!r} "
            f"({len(plan.document)} fields kept)"
        )
    for plan in missing_rekeys:
        lines.append(
            f"  {plan.collection}: _id {plan.old_id!r} → id {plan.new_id} "
            f"({len(plan.document)} fields kept)"
        )
    if not lines:
        return f'{database}: nothing to repair'
    header = (
        f"{database}: {len(merges)} merge(s), {len(key_rekeys)} key fix(es), "
        f"{len(missing_rekeys)} re-key(s)"
    )
    return "\n".join([header, *lines[:MAX_EXAMPLES * 20]])


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Repair the documents the document audit cannot address. Dry run "
            "unless --apply is given."
        )
    )
    parser.add_argument("--url", default=None, help="MongoDB URL (default: $MONGODB_URL)")
    parser.add_argument(
        "--database",
        action="append",
        default=None,
        help="database to repair, repeatable (default: $MONGODB_DATABASE)",
    )
    parser.add_argument(
        "--rekey",
        action="append",
        default=None,
        help=(
            "collections whose documents lack their key get a generated id "
            f"(default: {' '.join(DEFAULT_REKEY)})"
        ),
    )
    parser.add_argument("--apply", action="store_true", help="perform the writes")
    parser.add_argument(
        "--backup",
        default=None,
        help="backup path for --apply (default: data/repair-backups/<timestamp>.json)",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    url = (args.url or os.getenv("MONGODB_URL") or "").strip()
    if not url:
        print(
            "MONGODB_URL is not set; pass --url or set the environment variable.",
            file=sys.stderr,
        )
        return 2
    try:
        from pymongo import MongoClient
    except ImportError:
        print("pymongo is not installed; install the bot's requirements.", file=sys.stderr)
        return 2

    databases = args.database or [os.getenv("MONGODB_DATABASE", "discord_bot")]
    rekey_names = args.rekey if args.rekey is not None else list(DEFAULT_REKEY)

    client = MongoClient(url, serverSelectionTimeoutMS=8000, connectTimeoutMS=8000)
    try:
        try:
            client.admin.command("ping")
        except Exception as exc:  # noqa: BLE001 - reported to the operator
            print(f"could not reach MongoDB: {type(exc).__name__}: {exc}", file=sys.stderr)
            return 2

        for name in databases:
            database = client[name]
            merges = collect_merges(database)
            key_rekeys = collect_key_rekeys(database)
            missing_rekeys = collect_rekeys(database, rekey_names)
            print(render(name, merges, key_rekeys, missing_rekeys))
            if not (merges or key_rekeys or missing_rekeys):
                continue
            if not args.apply:
                print("  dry run — nothing written. Add --apply to perform this.")
                continue
            backup = Path(
                args.backup
                or f"data/repair-backups/{name}-{datetime.now(timezone.utc):%Y%m%dT%H%M%SZ}.json"
            )
            print(
                "  backup: "
                f"{write_backup(backup, name, merges, [*key_rekeys, *missing_rekeys])}"
            )
            # The merges go first: a key fix for a document that was part of a
            # duplicate group would otherwise insert over the merged document.
            for plan in merges:
                apply_merge(database[plan.collection], plan)
            for plan in [*key_rekeys, *missing_rekeys]:
                apply_rekey(database[plan.collection], plan)
            print(
                f"  applied {len(merges)} merge(s), {len(key_rekeys)} key fix(es), "
                f"{len(missing_rekeys)} re-key(s)"
            )
    finally:
        client.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
