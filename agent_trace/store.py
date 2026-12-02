"""Durable span store: concurrent, idempotent ingestion of partial span fragments into SQLite (WAL).

A fragment is any subset of a span's fields (a start-only record from one process, an end-only record from another,
a late attribute update). Fragments are stored as immutable rows keyed by a content hash, so redelivery is a no-op, and
they are folded at read time with a commutative, associative merge, so the merged span does not depend on arrival order.
"""
from __future__ import annotations

import contextlib
import hashlib
import json
import sqlite3
import threading
import time
from collections.abc import Iterable
from typing import Any

SCHEMA_VERSION = 1
# Version 0 (shipped first): fragments(seq, trace, span, digest, payload), no user_version set.
# Version 1: adds fragments.ingested (epoch seconds, 0 for rows that predate it) for retention.
_BASE = """
CREATE TABLE IF NOT EXISTS fragments (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    trace TEXT NOT NULL, span TEXT NOT NULL, digest TEXT NOT NULL, payload TEXT NOT NULL,
    UNIQUE (trace, span, digest)
);
CREATE INDEX IF NOT EXISTS fragments_trace ON fragments (trace);
"""


class SchemaError(RuntimeError):
    """The database was written by a newer version of this library."""


def _migrate(conn: sqlite3.Connection) -> None:
    """Bring the database to SCHEMA_VERSION. Safe under concurrent opens: the upgrade runs in one IMMEDIATE transaction and rechecks."""
    if conn.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION:
        return
    conn.execute("BEGIN IMMEDIATE")
    try:
        version = conn.execute("PRAGMA user_version").fetchone()[0]
        if version > SCHEMA_VERSION:
            raise SchemaError(f"database schema {version} is newer than this library's {SCHEMA_VERSION}")
        if version < 1:
            for stmt in [s.strip() for s in _BASE.split(";") if s.strip()]:
                conn.execute(stmt)
            cols = {r[1] for r in conn.execute("PRAGMA table_info(fragments)")}
            if "ingested" not in cols:
                conn.execute("ALTER TABLE fragments ADD COLUMN ingested REAL NOT NULL DEFAULT 0")
            conn.execute("CREATE INDEX IF NOT EXISTS fragments_ingested ON fragments (ingested)")
            conn.execute("PRAGMA user_version=1")
        conn.execute("COMMIT")
    except BaseException:
        conn.execute("ROLLBACK")
        raise


_FIELDS = {"trace", "span", "parent", "service", "name", "kind", "start", "end", "cost", "error", "attrs", "events"}


def _canon(obj: Any) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), allow_nan=False)


def validate(fragment: dict[str, Any]) -> dict[str, Any]:
    """Reject malformed fragments before they reach the store. Returns the fragment with ids coerced to strings."""
    if not isinstance(fragment, dict):
        raise ValueError("fragment must be an object")
    unknown = set(fragment) - _FIELDS
    if unknown:
        raise ValueError(f"unknown fields: {sorted(unknown)}")
    for key in ("trace", "span"):
        if fragment.get(key) in (None, ""):
            raise ValueError(f"fragment needs {key!r}")
    out = dict(fragment)
    out["trace"], out["span"] = str(out["trace"]), str(out["span"])
    if out.get("parent") is not None:
        out["parent"] = str(out["parent"])
    for key in ("start", "end", "cost"):
        value = out.get(key)
        if value is not None and (isinstance(value, bool) or not isinstance(value, (int, float)) or value != value or abs(value) == float("inf")):
            raise ValueError(f"{key} must be a finite number")
    if out.get("cost") is not None and out["cost"] < 0:
        raise ValueError("cost cannot be negative")
    if out.get("attrs") is not None and not isinstance(out["attrs"], dict):
        raise ValueError("attrs must be an object")
    if out.get("events") is not None and not isinstance(out["events"], list):
        raise ValueError("events must be a list")
    return out


def _pick(values: list[Any]) -> Any:
    """Deterministic, order-independent choice among conflicting scalars."""
    return min(values, key=_canon) if values else None


def merge(fragments: Iterable[dict[str, Any]]) -> dict[str, Any]:
    """Fold fragments of one span. Commutative and idempotent: start is the minimum seen, end the maximum, cost the maximum
    (a fragment carries the cost so far, not a delta), attributes merge per key, events union."""
    parents: list[Any] = []
    services: list[Any] = []
    names: list[Any] = []
    kinds: list[Any] = []
    starts: list[Any] = []
    ends: list[Any] = []
    costs: list[Any] = []
    errors: list[Any] = []
    attrs: dict[str, list[Any]] = {}
    events: dict[str, dict[str, Any]] = {}
    trace = span = ""
    for f in fragments:
        trace, span = f["trace"], f["span"]
        for bucket, key in ((parents, "parent"), (services, "service"), (names, "name"), (kinds, "kind"), (starts, "start"),
                            (ends, "end"), (costs, "cost"), (errors, "error")):
            if f.get(key) is not None:
                bucket.append(f[key])
        for k, v in (f.get("attrs") or {}).items():
            attrs.setdefault(k, []).append(v)
        for e in f.get("events") or []:
            events[_canon(e)] = e
    return {
        "trace": trace, "span": span, "parent": _pick(parents), "service": _pick(services) or "unknown", "name": _pick(names),
        "kind": _pick(kinds) or "span", "start": min(starts) if starts else None, "end": max(ends) if ends else None,
        "cost": max(costs) if costs else 0.0, "error": _pick(errors),
        "attrs": {k: _pick(v) for k, v in sorted(attrs.items())},
        "events": [events[k] for k in sorted(events)],
    }


class SpanStore:
    """SQLite-backed fragment store. Safe for many threads (one connection each) and many processes (WAL, busy timeout)."""

    def __init__(self, path: str, *, synchronous: str = "FULL", busy_ms: int = 30_000) -> None:
        if synchronous.upper() not in {"FULL", "NORMAL"}:
            raise ValueError("synchronous must be FULL or NORMAL")
        self.path, self._sync, self._busy = path, synchronous.upper(), busy_ms
        self._local = threading.local()
        conn = self._conn()
        _migrate(conn)

    def _conn(self) -> sqlite3.Connection:
        conn = getattr(self._local, "conn", None)
        if conn is None:
            conn = sqlite3.connect(self.path, timeout=self._busy / 1000, isolation_level=None)
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute(f"PRAGMA synchronous={self._sync}")
            conn.execute(f"PRAGMA busy_timeout={self._busy}")
            self._local.conn = conn
        return conn

    def close(self) -> None:
        conn = getattr(self._local, "conn", None)
        if conn is not None:
            conn.close()
            self._local.conn = None

    def __enter__(self) -> SpanStore:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def __del__(self) -> None:
        with contextlib.suppress(Exception):  # interpreter shutdown
            self.close()

    def ingest(self, fragments: Iterable[dict[str, Any]]) -> int:
        """Store a batch atomically. Returns the number of new fragments (redelivered ones are ignored). A bad fragment rejects the batch."""
        rows = []
        for f in fragments:
            f = validate(f)
            text = _canon(f)
            rows.append((f["trace"], f["span"], hashlib.sha256(text.encode()).hexdigest(), text))
        conn = self._conn()
        now = time.time()
        conn.execute("BEGIN IMMEDIATE")
        try:
            before = conn.total_changes
            conn.executemany("INSERT OR IGNORE INTO fragments (trace, span, digest, payload, ingested) VALUES (?,?,?,?,?)", [(*r, now) for r in rows])
            added = conn.total_changes - before
            conn.execute("COMMIT")
        except BaseException:
            conn.execute("ROLLBACK")
            raise
        return added

    def traces(self) -> list[str]:
        return [r[0] for r in self._conn().execute("SELECT DISTINCT trace FROM fragments ORDER BY trace")]

    def fragment_count(self) -> int:
        return int(self._conn().execute("SELECT COUNT(*) FROM fragments").fetchone()[0])

    def spans(self, trace: str) -> list[dict[str, Any]]:
        """Merged span records of one trace, sorted by id."""
        grouped: dict[str, list[dict[str, Any]]] = {}
        for span, payload in self._conn().execute("SELECT span, payload FROM fragments WHERE trace=? ORDER BY seq", (trace,)):
            grouped.setdefault(span, []).append(json.loads(payload))
        return [merge(grouped[k]) for k in sorted(grouped)]

    def compact(self, trace: str | None = None) -> int:
        """Replace each span's fragments with one merged fragment. The merged view is unchanged (the fold is idempotent).
        Returns the number of rows removed. Runs in one transaction."""
        conn = self._conn()
        conn.execute("BEGIN IMMEDIATE")
        try:
            where, args = ("WHERE trace=?", (trace,)) if trace is not None else ("", ())
            rows = conn.execute(f"SELECT trace, span, payload, ingested FROM fragments {where} ORDER BY seq", args).fetchall()
            grouped: dict[tuple[str, str], list[tuple[dict[str, Any], float]]] = {}
            for tr, sp, payload, ing in rows:
                grouped.setdefault((tr, sp), []).append((json.loads(payload), ing))
            removed = 0
            for (tr, sp), items in grouped.items():
                if len(items) < 2:
                    continue
                merged = merge([f for f, _ in items])
                text = _canon(merged)
                newest = max(i for _, i in items)
                conn.execute("DELETE FROM fragments WHERE trace=? AND span=?", (tr, sp))
                conn.execute("INSERT INTO fragments (trace, span, digest, payload, ingested) VALUES (?,?,?,?,?)",
                             (tr, sp, hashlib.sha256(text.encode()).hexdigest(), text, newest))
                removed += len(items) - 1
            conn.execute("COMMIT")
        except BaseException:
            conn.execute("ROLLBACK")
            raise
        return removed

    def expire(self, before: float) -> int:
        """Delete every trace whose newest fragment was ingested before ``before`` (epoch seconds). Rows written before schema
        version 1 carry ingested=0 and so expire under any positive cutoff. Returns fragments removed."""
        conn = self._conn()
        conn.execute("BEGIN IMMEDIATE")
        try:
            cur = conn.execute("DELETE FROM fragments WHERE trace IN (SELECT trace FROM fragments GROUP BY trace HAVING MAX(ingested) < ?)", (before,))
            n = cur.rowcount
            conn.execute("COMMIT")
        except BaseException:
            conn.execute("ROLLBACK")
            raise
        return int(n)

    def version(self) -> int:
        return int(self._conn().execute("PRAGMA user_version").fetchone()[0])

    def check(self) -> str:
        """SQLite integrity check; 'ok' when the file is sound."""
        return str(self._conn().execute("PRAGMA integrity_check").fetchone()[0])
