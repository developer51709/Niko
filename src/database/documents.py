"""JSON documents: the modern data API over the bot's collections.

Call sites pass and receive plain dictionaries instead of SQL strings.  Both
backends serve the same API, so a feature does not need a branch per database:

* MongoDB stores the documents natively.  Production collections were written
  by the legacy SQL translator, so the API still has to make sense of what that
  left behind: a composite primary key is joined into ``_id``, primary-key
  fields can exist only inside ``_id``, and JSON columns may still be text.
  Reads restore those fields and parse those columns; writes keep an existing
  document's ``_id`` so a migrated call site never duplicates a guild's row.
* SQLite serves the same tables through generated SQL, so an installation
  that has not moved to MongoDB keeps working during the deprecation window.
  ``_id`` is MongoDB's key and is not stored there.

Both share the primary-key and JSON-column knowledge in ``database`` so a
migrated call site addresses exactly the row its SQL predecessor did.
"""

from __future__ import annotations

import json
import re
from datetime import date, datetime
from typing import Any

from database import (
    JSON_COLUMNS,
    PRIMARY_KEYS,
    document_id,
    document_natural_key,
    primary_key_filter,
    restore_primary_key_fields,
)

_IDENTIFIER = re.compile(r"[A-Za-z_][A-Za-z0-9_]*\Z")

#: Update operators the document API understands.
UPDATE_OPERATORS = ("$set", "$inc", "$unset")


def _identifier(name: str) -> str:
    """A column or table name, refused unless it is a plain identifier."""
    if not isinstance(name, str) or not _IDENTIFIER.match(name):
        raise ValueError(f"not a valid column or table name: {name!r}")
    return name


def _decode_columns(collection: str, document: dict) -> dict:
    """Parse JSON columns still stored as text by the legacy SQL translator."""
    for column in JSON_COLUMNS.get(collection, ()):
        value = document.get(column)
        if isinstance(value, str) and value:
            try:
                document[column] = json.loads(value)
            except (TypeError, ValueError):
                pass
    return document


def decode_document(collection: str, document: dict) -> dict:
    """A stored document in the document API's shape."""
    decoded = dict(document)
    decoded = restore_primary_key_fields(collection, decoded, decoded.get("_id"))
    return _decode_columns(collection, decoded)


def _document_body(document: dict) -> dict:
    """Everything but ``_id``, which is the filter and never replaced."""
    return {key: value for key, value in document.items() if key != "_id"}


def _timestamp(value: Any) -> Any:
    """Serialise a datetime for storage the way the SQL layer did."""
    if isinstance(value, datetime):
        return value.strftime("%Y-%m-%d %H:%M:%S")
    if isinstance(value, date):
        return value.isoformat()
    return value


class MongoDocuments:
    """The document API over one MongoDB collection."""

    def __init__(self, name: str, collection) -> None:
        self.name = name
        self._collection = collection

    # ── reads ───────────────────────────────────────────────────────────
    def _filter(self, filter_doc: dict | None) -> dict:
        return primary_key_filter(self.name, dict(filter_doc or {}))

    async def read(
        self,
        filter_doc: dict | None = None,
        *,
        projection: Any = None,
        sort: list | None = None,
        limit: int | None = None,
        skip: int | None = None,
    ) -> list[dict]:
        cursor = self._collection.find(self._filter(filter_doc), projection)
        if sort:
            cursor = cursor.sort(sort)
        if skip:
            cursor = cursor.skip(int(skip))
        if limit is not None:
            cursor = cursor.limit(int(limit))
        documents = await cursor.to_list(length=None)
        return [decode_document(self.name, document) for document in documents]

    async def read_one(self, filter_doc: dict, projection: Any = None) -> dict | None:
        document = await self._collection.find_one(
            self._filter(filter_doc), projection
        )
        return decode_document(self.name, document) if isinstance(document, dict) else None

    async def count(self, filter_doc: dict | None = None) -> int:
        return int(await self._collection.count_documents(self._filter(filter_doc)))

    # ── writes ──────────────────────────────────────────────────────────
    async def write(self, document: dict, *, key: str | None = None) -> dict:
        """Create or replace one document, keyed by ``_id`` or ``document[key]``.

        An existing document is found by its natural key columns before the
        ``_id`` is computed, because legacy callers of the SQL layer wrote
        single-key documents with a bare ``_id`` and newer ones wrote the same
        key as text.  Replacing in place keeps both readable instead of
        creating a second row for the same guild or member.
        """
        document = {k: _timestamp(v) for k, v in document.items()}
        if key is not None:
            if key not in document:
                raise ValueError(f"{self.name}: document has no {key!r}")
            document.setdefault("_id", document[key])

        existing = None
        if "_id" in document:
            existing = await self._collection.find_one({"_id": document["_id"]})
        if existing is None:
            natural = document_natural_key(self.name, document)
            if natural:
                existing = await self._canonical(natural, document)
        if existing is not None:
            existing_id = existing.get("_id")
            await self._collection.replace_one(
                {"_id": existing_id}, _document_body(document), upsert=True
            )
            return {"id": existing_id, "created": False}

        new_id = document.get("_id")
        if new_id is None:
            new_id = document_id(self.name, document)
        if new_id is None:
            primary = PRIMARY_KEYS.get(self.name)
            raise ValueError(
                f"{self.name}: document has no primary key; pass _id or {primary!r}"
            )
        await self._collection.replace_one(
            {"_id": new_id}, _document_body(document), upsert=True
        )
        return {"id": new_id, "created": True}

    async def _canonical(self, natural: dict, document: dict) -> dict | None:
        """The existing document a write should replace when a key has several.

        Two writers that keyed the same guild differently (an int ``_id`` from
        the SQL layer, a text one from a later native write) leave two
        documents answering one lookup.  Picking the one whose ``_id`` is the
        collection's canonical key keeps a write landing on the same document
        every time instead of alternating between them; the duplicate itself
        is data to merge, which the repair script does.
        """
        candidates = await self._collection.find(natural).to_list(length=None)
        if not candidates:
            return None
        canonical = document_id(self.name, document)
        for candidate in candidates:
            if candidate.get("_id") == canonical:
                return candidate
        return candidates[0]

    async def update(
        self, filter_doc: dict, update: dict, *, upsert: bool = False
    ) -> dict:
        if not isinstance(update, dict) or not update:
            raise ValueError("update must be an object with $set, $inc or $unset")
        unknown = set(update) - set(UPDATE_OPERATORS)
        if unknown:
            raise ValueError(f"unsupported update operator(s): {sorted(unknown)}")

        natural_filter = dict(filter_doc or {})
        filter_doc = self._filter(natural_filter)
        if self._sets_key(update.get("$set") or {}):
            return await self._rekey(filter_doc, update)
        if upsert:
            # The natural key, not the collapsed ``_id`` filter: an upserted
            # document must be keyed the way a later lookup will look it up.
            update = self._with_upsert_id(natural_filter, update)

        result = await self._collection.update_one(
            filter_doc, update, upsert=upsert
        )
        return {
            "matched_count": int(getattr(result, "matched_count", 0) or 0),
            "modified_count": int(getattr(result, "modified_count", 0) or 0),
            "upserted_id": getattr(result, "upserted_id", None),
        }

    def _sets_key(self, set_fields: dict) -> bool:
        """Whether a ``$set`` touches the primary key (and so its ``_id``)."""
        primary = PRIMARY_KEYS.get(self.name)
        if primary is None:
            return False
        columns = primary if isinstance(primary, tuple) else (primary,)
        return any(column in set_fields for column in columns)

    async def _rekey(self, filter_doc: dict, update: dict) -> dict:
        """Apply an update that changes the primary key, moving ``_id`` with it.

        The SQL translator left ``_id`` stale on such an update, so a renamed
        row stopped being found by its key.  The new document is written first
        and the old one removed second, so an interrupted rename duplicates a
        row for a moment but never loses it.
        """
        document = await self._collection.find_one(filter_doc)
        if document is None:
            result = await self._collection.update_one(filter_doc, update)
            return {
                "matched_count": int(getattr(result, "matched_count", 0) or 0),
                "modified_count": int(getattr(result, "modified_count", 0) or 0),
                "upserted_id": None,
            }

        merged = _apply_update(
            {k: v for k, v in document.items() if k != "_id"}, update
        )
        new_id = document_id(self.name, merged)
        old_id = document.get("_id")
        if new_id is None or new_id == old_id:
            result = await self._collection.update_one({"_id": old_id}, update)
            return {
                "matched_count": int(getattr(result, "matched_count", 0) or 0),
                "modified_count": int(getattr(result, "modified_count", 0) or 0),
                "upserted_id": None,
            }
        if await self._collection.find_one({"_id": new_id}) is not None:
            raise ValueError(
                f"{self.name}: another document already uses the key {new_id!r}"
            )
        await self._collection.replace_one(
            {"_id": new_id}, {k: _timestamp(v) for k, v in merged.items()}, upsert=True
        )
        await self._collection.delete_one({"_id": old_id})
        return {"matched_count": 1, "modified_count": 1, "upserted_id": None}

    def _with_upsert_id(self, filter_doc: dict, update: dict) -> dict:
        """Give an upserted document the same key a lookup would use.

        The ``_id`` filter cannot supply fields to an inserted document, so
        the natural key columns are seeded too: without them a later write
        could not recognise the row as the one it is replacing.
        """
        if "_id" in filter_doc or any(
            isinstance(value, dict) for value in filter_doc.values()
        ):
            return update
        set_fields = update.get("$set") or {}
        set_on_insert = dict(update.get("$setOnInsert") or {})
        for column, value in filter_doc.items():
            if column not in set_fields and column not in set_on_insert:
                set_on_insert[column] = value
        merged = {**filter_doc, **set_fields}
        new_id = document_id(self.name, merged)
        if (
            new_id is not None
            and "_id" not in set_on_insert
            and "_id" not in set_fields
        ):
            set_on_insert["_id"] = new_id
        if not set_on_insert:
            return update
        return {**update, "$setOnInsert": set_on_insert}

    async def delete(self, filter_doc: dict, *, many: bool = False) -> int:
        filter_doc = self._filter(filter_doc)
        method = (
            self._collection.delete_many if many else self._collection.delete_one
        )
        result = await method(filter_doc)
        return int(getattr(result, "deleted_count", 0) or 0)


def _apply_update(document: dict, update: dict) -> dict:
    """Apply ``$set``/``$inc``/``$unset`` to a copy of one document."""
    merged = dict(document)
    for key, value in (update.get("$set") or {}).items():
        merged[key] = _timestamp(value)
    for key, value in (update.get("$inc") or {}).items():
        merged[key] = (merged.get(key) or 0) + value
    for key in update.get("$unset") or {}:
        merged.pop(key, None)
    return merged


class SQLiteDocuments:
    """The document API over one SQLite table.

    Documents map onto table columns, so the same rows stay visible to the
    legacy SQL call sites until they are migrated: a JSON column is written as
    text and parsed back, and the table's own primary key does the work of
    MongoDB's ``_id``.

    Filters support equality, ``None``, ``$in``/``$nin``/``$ne``, the four
    comparisons and ``$or``.  Anything else raises instead of being ignored, so
    a migrated call site cannot silently read the wrong rows on SQLite.
    """

    def __init__(self, pool, name: str) -> None:
        self.name = _identifier(name)
        self._pool = pool

    # ── encoding ────────────────────────────────────────────────────────
    def _json_columns(self) -> tuple:
        return JSON_COLUMNS.get(self.name, ())

    def _encode(self, column: str, value: Any) -> Any:
        if column in self._json_columns() and isinstance(value, (list, dict)):
            return json.dumps(value)
        return _timestamp(value)

    def _document(self, row) -> dict:
        return _decode_columns(self.name, dict(row))

    # ── filters ─────────────────────────────────────────────────────────
    def _conditions(self, filter_doc: dict | None) -> tuple[str, list]:
        clauses: list[str] = []
        args: list = []
        for key, value in (filter_doc or {}).items():
            if key == "$or":
                if not isinstance(value, list) or not value:
                    raise ValueError("$or expects a non-empty list")
                parts = [self._conditions(part) for part in value]
                clauses.append("(" + " OR ".join(f"({sql})" for sql, _ in parts) + ")")
                for _, part_args in parts:
                    args.extend(part_args)
                continue
            if key == "_id":
                raise ValueError(
                    f"{self.name}: SQLite documents have no _id; "
                    "filter on the table's key columns"
                )
            column = _identifier(key)
            if isinstance(value, dict):
                for operator, operand in value.items():
                    clause, operator_args = self._operator(column, operator, operand)
                    clauses.append(clause)
                    args.extend(operator_args)
            elif value is None:
                clauses.append(f"{column} IS NULL")
            else:
                clauses.append(f"{column} = ?")
                args.append(self._encode(column, value))
        return " AND ".join(clauses), args

    def _operator(self, column: str, operator: str, operand: Any) -> tuple[str, list]:
        comparisons = {
            "$ne": "!=",
            "$gt": ">",
            "$gte": ">=",
            "$lt": "<",
            "$lte": "<=",
        }
        if operator in ("$in", "$nin"):
            if not isinstance(operand, (list, tuple, set)):
                raise ValueError(f"{operator} expects a list")
            values = list(operand)
            if not values:
                return ("1 = 0" if operator == "$in" else "1 = 1"), []
            placeholders = ", ".join("?" for _ in values)
            keyword = "IN" if operator == "$in" else "NOT IN"
            return (
                f"{column} {keyword} ({placeholders})",
                [self._encode(column, value) for value in values],
            )
        if operator in comparisons:
            return f"{column} {comparisons[operator]} ?", [
                self._encode(column, operand)
            ]
        raise ValueError(f"{self.name}: SQLite documents do not support {operator}")

    def _where(self, filter_doc: dict | None) -> tuple[str, list]:
        clause, args = self._conditions(filter_doc)
        return (f" WHERE {clause}" if clause else ""), args

    # ── reads ───────────────────────────────────────────────────────────
    async def read(
        self,
        filter_doc: dict | None = None,
        *,
        projection: Any = None,
        sort: list | None = None,
        limit: int | None = None,
        skip: int | None = None,
    ) -> list[dict]:
        columns = "*"
        if projection:
            wanted = [
                _identifier(column)
                for column, include in projection.items()
                if include and column != "_id"
            ]
            if wanted:
                columns = ", ".join(wanted)
        where, args = self._where(filter_doc)
        sql = f"SELECT {columns} FROM {self.name}{where}"
        if sort:
            sql += " ORDER BY " + ", ".join(
                f"{_identifier(column)} {'DESC' if int(direction) < 0 else 'ASC'}"
                for column, direction in sort
            )
        if limit is not None:
            sql += " LIMIT ?"
            args.append(int(limit))
        elif skip:
            sql += " LIMIT -1"
        if skip:
            sql += " OFFSET ?"
            args.append(int(skip))
        return [self._document(row) for row in await self._pool.fetch(sql, *args)]

    async def read_one(self, filter_doc: dict, projection: Any = None) -> dict | None:
        documents = await self.read(filter_doc, projection=projection, limit=1)
        return documents[0] if documents else None

    async def count(self, filter_doc: dict | None = None) -> int:
        where, args = self._where(filter_doc)
        value = await self._pool.fetchval(
            f"SELECT COUNT(*) FROM {self.name}{where}", *args
        )
        return int(value or 0)

    # ── writes ──────────────────────────────────────────────────────────
    async def write(self, document: dict, *, key: str | None = None) -> dict:
        document = {k: v for k, v in document.items() if k != "_id"}
        if key is not None:
            if key not in document:
                raise ValueError(f"{self.name}: document has no {key!r}")
        if not document:
            raise ValueError(f"{self.name}: refusing to write an empty document")

        data = {column: self._encode(column, value) for column, value in document.items()}
        natural = document_natural_key(self.name, document)
        existed = False
        if natural:
            existed = await self.count({c: document[c] for c in natural}) > 0

        columns = list(data)
        placeholders = ", ".join("?" for _ in columns)
        await self._pool.execute(
            f"INSERT OR REPLACE INTO {self.name} ({', '.join(columns)}) "
            f"VALUES ({placeholders})",
            *[data[column] for column in columns],
        )
        identity = document.get(key) if key else document_id(self.name, document)
        return {"id": identity, "created": not existed}

    async def update(
        self, filter_doc: dict, update: dict, *, upsert: bool = False
    ) -> dict:
        if not isinstance(update, dict) or not update:
            raise ValueError("update must be an object with $set, $inc or $unset")
        unknown = set(update) - set(UPDATE_OPERATORS)
        if unknown:
            raise ValueError(f"unsupported update operator(s): {sorted(unknown)}")

        assignments: list[str] = []
        args: list = []
        for column, value in (update.get("$set") or {}).items():
            assignments.append(f"{_identifier(column)} = ?")
            args.append(self._encode(column, value))
        for column, value in (update.get("$inc") or {}).items():
            name = _identifier(column)
            assignments.append(f"{name} = COALESCE({name}, 0) + ?")
            args.append(value)
        for column in update.get("$unset") or {}:
            assignments.append(f"{_identifier(column)} = NULL")

        where, where_args = self._where(filter_doc)
        matched = await self.count(filter_doc)
        if matched and assignments:
            await self._pool.execute(
                f"UPDATE {self.name} SET {', '.join(assignments)}{where}",
                *args,
                *where_args,
            )
        if not matched and upsert and assignments:
            merged = {
                column: value
                for column, value in (filter_doc or {}).items()
                if not isinstance(value, dict)
            }
            merged.update(
                {column: value for column, value in (update.get("$set") or {}).items()}
            )
            # An upserted counter starts at its increment, as SQL's
            # INSERT ... ON CONFLICT DO UPDATE SET n = n + x would.
            merged.update(
                {column: value for column, value in (update.get("$inc") or {}).items()}
            )
            if merged:
                created = await self.write(merged)
                return {
                    "matched_count": 0,
                    "modified_count": 0,
                    "upserted_id": created["id"],
                }
        return {"matched_count": matched, "modified_count": matched, "upserted_id": None}

    async def delete(self, filter_doc: dict, *, many: bool = False) -> int:
        where, args = self._where(filter_doc)
        matched = await self.count(filter_doc)
        if not matched:
            return 0
        if many:
            await self._pool.execute(f"DELETE FROM {self.name}{where}", *args)
            return matched
        await self._pool.execute(
            f"DELETE FROM {self.name} WHERE rowid IN "
            f"(SELECT rowid FROM {self.name}{where} LIMIT 1)",
            *args,
        )
        return 1
