"""In-memory MongoDB collection stand-ins for the database tests.

Two flavours, because the code has two clients: ``Collection`` serves the
async document API (motor), and ``SyncCollection`` serves the synchronous
pymongo scripts.  Both share the same matching and storage, and record every
write so a test can prove a dry run stayed read-only.

``documents`` maps ``_id`` to the stored document, so an int key and a text key
are two different documents — which is exactly the duplicate the audit reports.
"""

from __future__ import annotations

from types import SimpleNamespace


def _matches(document: dict, filter_doc: dict | None) -> bool:
    for key, expected in (filter_doc or {}).items():
        actual = document.get(key)
        if isinstance(expected, dict):
            for operator, operand in expected.items():
                if operator == "$in" and actual not in operand:
                    return False
                if operator == "$ne" and actual == operand:
                    return False
                if operator == "$gt" and not (actual is not None and actual > operand):
                    return False
                if operator == "$gte" and not (actual is not None and actual >= operand):
                    return False
                if operator == "$lt" and not (actual is not None and actual < operand):
                    return False
                if operator == "$lte" and not (actual is not None and actual <= operand):
                    return False
            continue
        if actual != expected:
            return False
    return True


def _project(document: dict, projection: dict | None) -> dict:
    if not projection:
        return dict(document)
    projected = {
        key: document.get(key)
        for key, include in projection.items()
        if include and key in document
    }
    if "_id" in document:
        projected["_id"] = document["_id"]
    return projected


class Cursor:
    """Projects when documents are read, so a sort sees every stored field.

    MongoDB sorts and pages the stored documents and only then applies the
    projection; projecting first would make a sort on an unprojected field look
    like every document had the same value.
    """

    def __init__(self, documents, projection=None):
        self._documents = list(documents)
        self._projection = projection

    def sort(self, keys):
        for key, direction in reversed(list(keys)):
            self._documents.sort(
                key=lambda document: document.get(key) or 0,
                reverse=int(direction) < 0,
            )
        return self

    def skip(self, count):
        self._documents = self._documents[int(count):]
        return self

    def limit(self, count):
        self._documents = self._documents[: int(count)]
        return self

    def __iter__(self):
        return iter(
            [_project(document, self._projection) for document in self._documents]
        )

    def __aiter__(self):
        return self

    async def __anext__(self):
        if not self._documents:
            raise StopAsyncIteration
        return _project(self._documents.pop(0), self._projection)

    async def to_list(self, length=None):
        return [
            _project(document, self._projection) for document in self._documents
        ]


class _CollectionBase:
    def __init__(self, documents: dict | None = None):
        self.documents = documents if documents is not None else {}
        self.writes: list[tuple] = []

    def _find(self, filter_doc=None, projection=None, batch_size=None):
        return Cursor(
            [
                dict(document)
                for document in self.documents.values()
                if _matches(document, filter_doc)
            ],
            projection,
        )

    def _find_one(self, filter_doc=None, projection=None):
        for document in self.documents.values():
            if _matches(document, filter_doc):
                return _project(document, projection)
        return None

    def _insert_one(self, document):
        self.writes.append(("insert_one", dict(document)))
        self.documents[document["_id"]] = dict(document)

    def _replace_one(self, filter_doc, replacement, upsert=False):
        key = filter_doc["_id"]
        self.writes.append(("replace_one", key))
        if key not in self.documents and not upsert:
            return
        self.documents[key] = {"_id": key, **replacement}

    def _delete_one(self, filter_doc):
        self.writes.append(("delete_one", filter_doc))
        for key, document in list(self.documents.items()):
            if _matches(document, filter_doc):
                del self.documents[key]
                return 1
        return 0

    def _delete_many(self, filter_doc):
        self.writes.append(("delete_many", filter_doc))
        deleted = 0
        for key, document in list(self.documents.items()):
            if _matches(document, filter_doc):
                del self.documents[key]
                deleted += 1
        return deleted


class Collection(_CollectionBase):
    """The async (motor) surface used by ``database.documents``."""

    def find(self, filter_doc=None, projection=None, batch_size=None):
        return self._find(filter_doc, projection)

    async def find_one(self, filter_doc=None, projection=None):
        return self._find_one(filter_doc, projection)

    async def insert_one(self, document):
        self._insert_one(document)

    async def replace_one(self, filter_doc, replacement, upsert=False):
        self._replace_one(filter_doc, replacement, upsert)

    async def update_one(self, filter_doc, update, upsert=False):
        self.writes.append(("update_one", filter_doc))
        for document in self.documents.values():
            if not _matches(document, filter_doc):
                continue
            for key, value in (update.get("$set") or {}).items():
                document[key] = value
            for key, value in (update.get("$inc") or {}).items():
                document[key] = (document.get(key) or 0) + value
            return SimpleNamespace(matched_count=1, modified_count=1, upserted_id=None)
        if upsert:
            document = dict(update.get("$setOnInsert") or {})
            document.update(update.get("$set") or {})
            for key, value in (update.get("$inc") or {}).items():
                document[key] = (document.get(key) or 0) + value
            if document.get("_id") is not None:
                self.documents[document["_id"]] = document
            return SimpleNamespace(matched_count=0, modified_count=0, upserted_id=document.get("_id"))
        return SimpleNamespace(matched_count=0, modified_count=0, upserted_id=None)

    async def delete_one(self, filter_doc):
        return SimpleNamespace(deleted_count=self._delete_one(filter_doc))

    async def delete_many(self, filter_doc):
        return SimpleNamespace(deleted_count=self._delete_many(filter_doc))

    async def count_documents(self, filter_doc):
        return sum(
            1
            for document in self.documents.values()
            if _matches(document, filter_doc)
        )


class SyncCollection(_CollectionBase):
    """The synchronous (pymongo) surface used by the audit and repair scripts."""

    find = _CollectionBase._find
    find_one = _CollectionBase._find_one
    insert_one = _CollectionBase._insert_one
    replace_one = _CollectionBase._replace_one
    delete_one = _CollectionBase._delete_one
    delete_many = _CollectionBase._delete_many

    def count_documents(self, filter_doc):
        return sum(
            1
            for document in self.documents.values()
            if _matches(document, filter_doc)
        )


class Database:
    def __init__(self, collections: dict[str, SyncCollection] | None = None):
        self.collections = collections or {}

    def __getitem__(self, name: str) -> SyncCollection:
        return self.collections.setdefault(name, SyncCollection())

    def list_collection_names(self):
        return list(self.collections)


class Client:
    """A synchronous client for the scripts (``pymongo.MongoClient``)."""

    def __init__(self, collections: dict[str, SyncCollection] | None = None):
        self.database = Database(collections)
        self.admin = self

    def command(self, name):
        return {"ok": 1}

    def __getitem__(self, name: str) -> Database:
        return self.database

    def close(self):
        pass
