"""Multi-tenant SQLite and in-memory persistence for DeerFlow Boost sessions."""

from __future__ import annotations

import copy
import json
import sqlite3
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from threading import Lock
from typing import Any, Protocol

SCHEMA_VERSION = 1
VALID_PHASES = ("explore", "plan", "review", "execute", "verify")
VALID_STATUSES = ("idle", "active", "completed", "cancelled")
VALID_PROFILES = ("standard", "strict")


@dataclass(frozen=True, slots=True)
class LoadResult:
    state: dict[str, Any] | None
    corrupted: bool = False
    reason: str | None = None


class BoostStore(Protocol):
    """Owner + thread scoped persistence boundary."""

    def load(self, owner: str, thread_id: str) -> LoadResult: ...

    def save(self, owner: str, thread_id: str, state: dict[str, Any]) -> None: ...

    def delete(self, owner: str, thread_id: str) -> None: ...


class MemoryBoostStore:
    """Thread-safe in-memory store for tests and ephemeral deployments."""

    def __init__(self) -> None:
        self._lock = Lock()
        self._records: dict[tuple[str, str], Any] = {}

    def load(self, owner: str, thread_id: str) -> LoadResult:
        with self._lock:
            raw = self._records.get((owner, thread_id))
        return _decode_state(raw)

    def save(self, owner: str, thread_id: str, state: dict[str, Any]) -> None:
        with self._lock:
            self._records[(owner, thread_id)] = copy.deepcopy(state)

    def delete(self, owner: str, thread_id: str) -> None:
        with self._lock:
            self._records.pop((owner, thread_id), None)

    def put_raw_for_test(self, owner: str, thread_id: str, raw: Any) -> None:
        with self._lock:
            self._records[(owner, thread_id)] = raw


class SqliteBoostStore:
    """Deployment-owned SQLite store scoped strictly by (owner, thread_id)."""

    def __init__(self, path: Path) -> None:
        if not path.is_absolute():
            raise ValueError("SQLite storage_path must be an absolute path.")
        self._path = path
        self._path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = Lock()
        with closing(self._connect()) as db, db:
            db.execute(
                """
                CREATE TABLE IF NOT EXISTS boost_sessions (
                    owner TEXT NOT NULL,
                    thread_id TEXT NOT NULL,
                    state_json TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY (owner, thread_id)
                )
                """
            )

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self._path, timeout=10)
        conn.row_factory = sqlite3.Row
        return conn

    def load(self, owner: str, thread_id: str) -> LoadResult:
        with self._lock:
            try:
                with closing(self._connect()) as db:
                    row = db.execute(
                        "SELECT state_json FROM boost_sessions WHERE owner = ? AND thread_id = ?",
                        (owner, thread_id),
                    ).fetchone()
            except sqlite3.Error as exc:
                return LoadResult(state=None, corrupted=True, reason=f"SQLite read error: {exc}")
        if row is None:
            return LoadResult(state=None, corrupted=False)
        return _decode_state(row["state_json"])

    def save(self, owner: str, thread_id: str, state: dict[str, Any]) -> None:
        payload = json.dumps(state, ensure_ascii=False)
        updated_at = str(state.get("updated_at", ""))
        with self._lock, closing(self._connect()) as db, db:
            db.execute(
                """
                INSERT INTO boost_sessions (owner, thread_id, state_json, updated_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(owner, thread_id)
                DO UPDATE SET state_json = excluded.state_json, updated_at = excluded.updated_at
                """,
                (owner, thread_id, payload, updated_at),
            )

    def delete(self, owner: str, thread_id: str) -> None:
        with self._lock, closing(self._connect()) as db, db:
            db.execute(
                "DELETE FROM boost_sessions WHERE owner = ? AND thread_id = ?",
                (owner, thread_id),
            )


def is_valid_state(value: Any) -> bool:
    if not isinstance(value, dict):
        return False
    if value.get("schema_version") != SCHEMA_VERSION:
        return False
    if value.get("status") not in VALID_STATUSES:
        return False
    if value.get("profile") not in VALID_PROFILES:
        return False
    if value.get("phase") not in VALID_PHASES:
        return False
    if not isinstance(value.get("session_id"), str) or not value["session_id"]:
        return False
    if not isinstance(value.get("goal"), str) or not value["goal"]:
        return False
    artifacts = value.get("artifacts")
    if not isinstance(artifacts, dict):
        return False
    if not (
        isinstance(artifacts.get("explore_notes"), list)
        and isinstance(artifacts.get("plan_summary"), str)
        and isinstance(artifacts.get("acceptance_criteria"), list)
        and isinstance(artifacts.get("execution_summary"), str)
        and isinstance(artifacts.get("touched_areas"), list)
    ):
        return False
    return (
        isinstance(value.get("reviews"), list)
        and isinstance(value.get("verifications"), list)
        and isinstance(value.get("history"), list)
    )


def _decode_state(raw: Any) -> LoadResult:
    if raw is None:
        return LoadResult(state=None, corrupted=False)
    parsed = raw
    if isinstance(raw, str):
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError:
            return LoadResult(state=None, corrupted=True, reason="Stored Boost state contains malformed JSON.")
    if not is_valid_state(parsed):
        return LoadResult(state=None, corrupted=True, reason="Stored Boost state failed schema validation.")
    return LoadResult(state=copy.deepcopy(parsed), corrupted=False)
