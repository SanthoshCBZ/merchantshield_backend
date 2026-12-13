from copy import deepcopy
from uuid import uuid4

import pytest
from pymongo.errors import DuplicateKeyError

import main


class MemoryCollection:
    def __init__(self):
        self.documents = {}
        self.indexes = []

    def create_index(self, *args, **kwargs):
        self.indexes.append((args, kwargs))
        return None

    def find_one(self, query, projection=None):
        for document in self.documents.values():
            if self._matches(document, query):
                return self._project(document, projection)
        return None

    def find(self, query=None, projection=None):
        query = query or {}
        documents = [
            deepcopy(document)
            for document in self.documents.values()
            if self._matches(document, query)
        ]
        if projection and all(value == 0 for value in projection.values()):
            for document in documents:
                for field, value in projection.items():
                    if value == 0 and field != "_id":
                        document.pop(field, None)
        return MemoryCursor(documents)

    def insert_one(self, document):
        stored = deepcopy(document)
        stored.setdefault("_id", str(uuid4()))
        if stored["_id"] in self.documents or self._email_exists(stored):
            raise DuplicateKeyError("duplicate key")
        self.documents[stored["_id"]] = stored

    def delete_many(self, query):
        ids = [
            document_id
            for document_id, document in self.documents.items()
            if self._matches(document, query)
        ]
        for document_id in ids:
            del self.documents[document_id]

    def bulk_write(self, operations, ordered=False):
        for operation in operations:
            existing = self.find_one(operation._filter)
            if existing is None:
                if operation._upsert:
                    self.insert_one(operation._doc)
                continue
            self.documents.pop(existing["_id"], None)
            self.insert_one(operation._doc)

    def _email_exists(self, document):
        email = document.get("email")
        return email is not None and any(
            stored.get("email") == email for stored in self.documents.values()
        )

    @staticmethod
    def _project(document, projection):
        if not projection:
            return deepcopy(document)
        included = {field for field, value in projection.items() if value}
        if included:
            included.add("_id")
            return {
                field: deepcopy(value)
                for field, value in document.items()
                if field in included
            }
        return {
            field: deepcopy(value)
            for field, value in document.items()
            if not projection.get(field, 0)
        }

    @classmethod
    def _matches(cls, document, query):
        for field, expected in query.items():
            if field == "$or":
                if not any(cls._matches(document, clause) for clause in expected):
                    return False
            elif isinstance(expected, dict):
                if "$gt" in expected and not document.get(field, "") > expected["$gt"]:
                    return False
                if "$in" in expected and document.get(field) not in expected["$in"]:
                    return False
            elif document.get(field) != expected:
                return False
        return True


class MemoryCursor:
    def __init__(self, documents):
        self.documents = documents

    def sort(self, field, direction=1):
        self.documents.sort(
            key=lambda document: document.get(field),
            reverse=direction < 0,
        )
        return self

    def limit(self, count):
        self.documents = self.documents[:count]
        return self

    def __iter__(self):
        return iter(self.documents)

class MemoryDatabase:
    def __init__(self):
        self.collections = {}

    def __getitem__(self, name):
        return self.collections.setdefault(name, MemoryCollection())


class MemoryMongoClient:
    def __init__(self):
        self.databases = {}

    def __getitem__(self, name):
        return self.databases.setdefault(name, MemoryDatabase())

    def close(self):
        return None


@pytest.fixture
def fake_mongo(monkeypatch):
    client = MemoryMongoClient()

    def create_client(*args, **kwargs):
        client.connection_arguments = (args, kwargs)
        return client

    monkeypatch.setattr(main, "MongoClient", create_client)
    return client
