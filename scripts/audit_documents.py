#!/usr/bin/env python3
"""Read-only audit: can the JSON document API find every production document?

The document API (``database.documents``) addresses a row by its collection's
natural key (``PRIMARY_KEYS``) and, on MongoDB, collapses that key onto ``_id``.
Collections written by the old SQL translator usually match that contract, but
a hand-written document, a migrated import, or a key stored in an unexpected
type will not.  A migrated call site would then read nothing for that row —
usually presenting as "the setting reset" rather than as an error.

This script answers, before a collection's call sites are migrated:

* **unreachable-by-key** — the document stores its key columns, but a keyed
  lookup builds an ``_id`` filter this document does not match.
* **missing-key-fields** — the document does not store one of its key columns,
  so the API can only guess the key from ``_id``.
* **duplicate-key** — several documents answer the same keyed lookup; a write
  updates one and leaves the rest stale.
* **unparsable-json-column** — a JSON column is text that is not valid JSON, so
  readers receive a raw string where they expect a list or object.
* **undeclared-key** — the collection has documents but no ``PRIMARY_KEYS``
  entry, so the API falls back to its heuristics.

It only ever reads: ``ping``, ``list_collection_names`` and ``find``.  Nothing
is written, updated or created, and no index is built.

Usage::

    MONGODB_URL='mongodb://…' MONGODB_DATABASE=discord_bot \
        python3 scripts/audit_documents.py

    # The music and error-report stores live in sibling databases.
    python3 scripts/audit_documents.py --database discord_bot_music

    # Cap the scan per collection (a capped run says so in its output).
    python3 scripts/audit_documents.py --limit 50000

Exit status: 0 no problems, 1 problems found, 2 could not run.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable

SRC = Path(__file__).resolve().parents[1] / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from database import JSON_COLUMNS, PRIMARY_KEYS  # noqa: E402
from database import document_natural_key, primary_key_filter  # noqa: E402

#: Finding kinds that mean a migrated call site would misbehave.
ERROR_KINDS = (
    "unreachable-by-key",
    "missing-key-fields",
    "duplicate-key",
    "unparsable-json-column",
)

#: Examples kept per finding, so a broken collection cannot flood the report.
MAX_EXAMPLES = 3


@dataclass(frozen=True)
class Finding:
    collection: str
    kind: str
    detail: str

    @property
    def is_error(self) -> bool:
        return self.kind in ERROR_KINDS


@dataclass
class CollectionReport:
    name: str
    documents: int = 0
    sampled: bool = False
    findings: list[Finding] = field(default_factory=list)

    @property
    def errors(self) -> list[Finding]:
        return [finding for finding in self.findings if finding.is_error]

    @property
    def warnings(self) -> list[Finding]:
        return [finding for finding in self.findings if not finding.is_error]


@dataclass
class AuditReport:
    database: str
    collections: list[CollectionReport] = field(default_factory=list)

    @property
    def errors(self) -> int:
        return sum(len(report.errors) for report in self.collections)

    @property
    def warnings(self) -> int:
        return sum(len(report.warnings) for report in self.collections)

    @property
    def documents(self) -> int:
        return sum(report.documents for report in self.collections)


def _matches(document: dict, filter_doc: dict) -> bool:
    """Whether ``document`` answers the (``_id``-only) keyed lookup."""
    for key, expected in filter_doc.items():
        actual = document.get(key)
        if isinstance(expected, dict) and "$in" in expected:
            if actual not in expected["$in"]:
                return False
        elif actual != expected:
            return False
    return True


def audit_document(collection: str, document: dict) -> list[Finding]:
    """The findings for one stored document."""
    declared = PRIMARY_KEYS.get(collection)
    if declared is None:
        return []
    columns = declared if isinstance(declared, tuple) else (declared,)
    findings: list[Finding] = []

    missing = [column for column in columns if document.get(column) is None]
    if missing:
        findings.append(
            Finding(
                collection,
                "missing-key-fields",
                f"_id {document.get('_id')!r} does not store "
                f"{', '.join(missing)}; a keyed lookup can only guess the key "
                "from _id",
            )
        )
        return findings

    key = document_natural_key(collection, document)
    if key is not None:
        looked_up = primary_key_filter(collection, key)
        if not _matches(document, looked_up):
            findings.append(
                Finding(
                    collection,
                    "unreachable-by-key",
                    f"stores key {key} but _id is {document.get('_id')!r}; a "
                    f"keyed lookup filters {looked_up} and misses it",
                )
            )

    for column in JSON_COLUMNS.get(collection, ()):
        value = document.get(column)
        if isinstance(value, str) and value:
            try:
                json.loads(value)
            except (TypeError, ValueError):
                findings.append(
                    Finding(
                        collection,
                        "unparsable-json-column",
                        f"_id {document.get('_id')!r} has {column} as text that "
                        "is not valid JSON; readers get the raw string",
                    )
                )
    return findings


def audit_collection(
    collection: str, documents: Iterable[dict], *, limit: int | None = None
) -> CollectionReport:
    """Audit one collection from a stream of documents."""
    report = CollectionReport(name=collection)
    keys: dict[str, list] = {}
    for document in documents:
        if limit is not None and report.documents >= limit:
            report.sampled = True
            break
        report.documents += 1
        report.findings.extend(audit_document(collection, document))
        key = document_natural_key(collection, document)
        if key is None:
            continue
        signature = json.dumps(
            primary_key_filter(collection, key), sort_keys=True, default=str
        )
        entry = keys.setdefault(signature, [0, []])
        entry[0] += 1
        if len(entry[1]) < MAX_EXAMPLES:
            entry[1].append(document.get("_id"))

    for signature, (total, ids) in keys.items():
        if total > 1:
            report.findings.append(
                Finding(
                    collection,
                    "duplicate-key",
                    f"{total} documents answer the same keyed lookup {signature} "
                    f"(e.g. _id {ids}); a write updates one and leaves the rest",
                )
            )

    if PRIMARY_KEYS.get(collection) is None and report.documents:
        report.findings.insert(
            0,
            Finding(
                collection,
                "undeclared-key",
                "has documents but no PRIMARY_KEYS entry; the document API falls "
                "back to its heuristics, so its keyed lookups are not guaranteed",
            ),
        )
    return report


def render(report: AuditReport) -> str:
    """The human-readable report."""
    lines = [
        f'Niko document API audit — database "{report.database}" (read-only)',
        f"Checked {len(report.collections)} collection(s), "
        f"{report.documents:,} document(s).",
        "",
    ]
    errors = [item for item in report.collections if item.errors]
    warnings = [item for item in report.collections if item.warnings]

    lines.append("ERRORS")
    if not errors:
        lines.append("  none — the document API can address every document it read")
    for item in errors:
        suffix = " (scan capped)" if item.sampled else ""
        lines.append(f"  {item.name}: {item.documents:,} document(s){suffix}")
        for finding in item.errors:
            lines.append(f"    {finding.kind}: {finding.detail}")
    lines.append("")

    lines.append("WARNINGS")
    if not warnings:
        lines.append("  none")
    for item in warnings:
        for finding in item.warnings:
            lines.append(f"  {item.name}: {finding.kind}: {finding.detail}")
    lines.append("")

    outcome = "problems found" if report.errors else "clean"
    lines.append(f"Result: {report.errors} error(s), {report.warnings} warning(s) — {outcome}.")
    if any(item.sampled for item in report.collections):
        lines.append(
            "A capped scan does not cover every document; re-run without --limit "
            "before trusting a clean result."
        )
    return "\n".join(lines)


def _projection(collection: str) -> dict:
    declared = PRIMARY_KEYS.get(collection)
    columns: list[str] = []
    if isinstance(declared, tuple):
        columns.extend(declared)
    elif declared:
        columns.append(declared)
    columns.extend(JSON_COLUMNS.get(collection, ()))
    # _id is always returned; everything else is only what the audit reads.
    return {"_id": 1, **{column: 1 for column in columns}}


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Read-only check that the JSON document API can find every stored "
            "document in one MongoDB database."
        )
    )
    parser.add_argument(
        "--url",
        default=None,
        help="MongoDB connection string (default: $MONGODB_URL)",
    )
    parser.add_argument(
        "--database",
        action="append",
        default=None,
        help=(
            "database to audit, repeatable (default: $MONGODB_DATABASE or "
            "discord_bot). The music and error-report stores are "
            "<database>_music and <database>_error_reports."
        ),
    )
    parser.add_argument(
        "--collection",
        action="append",
        default=None,
        help="limit the audit to these collections, repeatable",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=0,
        help="scan at most this many documents per collection (0 = all)",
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

    databases = args.database or [
        os.getenv("MONGODB_DATABASE", "discord_bot")
    ]
    limit = args.limit if args.limit and args.limit > 0 else None
    wanted = set(args.collection or ())
    reports: list[AuditReport] = []
    client = MongoClient(url, serverSelectionTimeoutMS=8000, connectTimeoutMS=8000)
    try:
        try:
            client.admin.command("ping")
        except Exception as exc:  # noqa: BLE001 - reported to the operator
            print(f"could not reach MongoDB: {type(exc).__name__}: {exc}", file=sys.stderr)
            return 2

        for name in databases:
            database = client[name]
            try:
                existing = sorted(
                    collection
                    for collection in database.list_collection_names()
                    if not collection.startswith("system.")
                )
            except Exception as exc:  # noqa: BLE001
                print(
                    f"could not list {name!r}: {type(exc).__name__}: {exc}",
                    file=sys.stderr,
                )
                return 2
            report = AuditReport(database=name)
            for collection in existing:
                if wanted and collection not in wanted:
                    continue
                documents = database[collection].find(
                    {}, _projection(collection), batch_size=1000
                )
                report.collections.append(
                    audit_collection(collection, documents, limit=limit)
                )
            for missing in sorted(wanted - set(existing)):
                print(f"warning: {name} has no collection {missing!r}", file=sys.stderr)
            reports.append(report)
    finally:
        client.close()

    for report in reports:
        print(render(report))
        print()
    return 1 if any(report.errors for report in reports) else 0


if __name__ == "__main__":
    raise SystemExit(main())
