"""Document store. MemoryStore for tests and demos; PostgresStore for the compose stack.

One table, `records(kind, id, data jsonb)`, keeps the project small. Machine slots are shared state, so the store
offers two conditional writes (the DynamoDB condition-expression stand-in):
  - put_if_absent: create a record only if no record with that id exists
  - replace_if:    replace a record only if its stored `version` equals the expected version
Both are atomic: MemoryStore uses a lock, PostgresStore uses one SQL statement.
"""

from __future__ import annotations

import json
import threading
import uuid
from typing import Any, Protocol


class Store(Protocol):
    def put(self, kind: str, record: dict[str, Any]) -> dict[str, Any]: ...
    def get(self, kind: str, record_id: str) -> dict[str, Any] | None: ...
    def list(self, kind: str) -> list[dict[str, Any]]: ...
    def put_if_absent(self, kind: str, record: dict[str, Any]) -> bool: ...
    def replace_if(self, kind: str, record_id: str, expected_version: int, record: dict[str, Any]) -> bool: ...


class MemoryStore:
    def __init__(self) -> None:
        self._data: dict[tuple[str, str], dict[str, Any]] = {}
        self._lock = threading.Lock()

    def put(self, kind: str, record: dict[str, Any]) -> dict[str, Any]:
        rec = dict(record)
        rec.setdefault("id", str(uuid.uuid4()))
        with self._lock:
            self._data[(kind, rec["id"])] = rec
        return dict(rec)

    def get(self, kind: str, record_id: str) -> dict[str, Any] | None:
        with self._lock:
            rec = self._data.get((kind, record_id))
        return dict(rec) if rec else None

    def list(self, kind: str) -> list[dict[str, Any]]:
        with self._lock:
            return [dict(v) for (k, _), v in self._data.items() if k == kind]

    def put_if_absent(self, kind: str, record: dict[str, Any]) -> bool:
        with self._lock:
            if (kind, record["id"]) in self._data:
                return False
            self._data[(kind, record["id"])] = dict(record)
            return True

    def replace_if(self, kind: str, record_id: str, expected_version: int, record: dict[str, Any]) -> bool:
        with self._lock:
            current = self._data.get((kind, record_id))
            if current is None or current.get("version") != expected_version:
                return False
            self._data[(kind, record_id)] = dict(record)
            return True


class PostgresStore:  # pragma: no cover (exercised by the compose check)
    """Stores records as JSONB. Creates its table on first use."""

    def __init__(self, database_url: str) -> None:
        import psycopg

        self._conn = psycopg.connect(database_url, autocommit=True)
        self._conn.execute(
            "CREATE TABLE IF NOT EXISTS records ("
            " kind text NOT NULL, id text NOT NULL, data jsonb NOT NULL,"
            " created_at timestamptz NOT NULL DEFAULT now(), PRIMARY KEY (kind, id))"
        )

    def put(self, kind: str, record: dict[str, Any]) -> dict[str, Any]:
        rec = dict(record)
        rec.setdefault("id", str(uuid.uuid4()))
        self._conn.execute(
            "INSERT INTO records (kind, id, data) VALUES (%s, %s, %s::jsonb) "
            "ON CONFLICT (kind, id) DO UPDATE SET data = EXCLUDED.data",
            (kind, rec["id"], json.dumps(rec)),
        )
        return rec

    def get(self, kind: str, record_id: str) -> dict[str, Any] | None:
        row = self._conn.execute("SELECT data FROM records WHERE kind = %s AND id = %s", (kind, record_id)).fetchone()
        return row[0] if row else None

    def list(self, kind: str) -> list[dict[str, Any]]:
        return [r[0] for r in self._conn.execute("SELECT data FROM records WHERE kind = %s ORDER BY created_at", (kind,)).fetchall()]

    def put_if_absent(self, kind: str, record: dict[str, Any]) -> bool:
        cur = self._conn.execute(
            "INSERT INTO records (kind, id, data) VALUES (%s, %s, %s::jsonb) ON CONFLICT (kind, id) DO NOTHING",
            (kind, record["id"], json.dumps(record)),
        )
        return cur.rowcount == 1

    def replace_if(self, kind: str, record_id: str, expected_version: int, record: dict[str, Any]) -> bool:
        cur = self._conn.execute(
            "UPDATE records SET data = %s::jsonb WHERE kind = %s AND id = %s AND (data->>'version')::int = %s",
            (json.dumps(record), kind, record_id, expected_version),
        )
        return cur.rowcount == 1


def build_store(database_url: str | None) -> Store:
    return PostgresStore(database_url) if database_url else MemoryStore()
