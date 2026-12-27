"""The program's memory: one SQLite file, one lock, plain dicts in and out."""

from __future__ import annotations

import json
import secrets
import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

# "json" columns are turned into lists and dicts on the way out, "bool" ones into True/False.
TABLES: dict[str, dict[str, str]] = {
    "songs": {
        "id": "TEXT PRIMARY KEY", "title": "TEXT", "artist": "TEXT", "link": "TEXT", "hashtags": "json",
        "status": "TEXT", "error": "TEXT", "audio": "TEXT", "playback": "TEXT", "cover": "TEXT",
        "analysis": "json", "confirmed": "bool", "deleted": "bool", "created": "TEXT", "caption": "TEXT",
    },
    # One press of "Make videos". Kept so a restart, or a remix weeks later, knows what was asked for.
    "batches": {
        "id": "TEXT PRIMARY KEY", "song_id": "TEXT", "request": "json", "seed": "INTEGER", "created": "TEXT",
    },
    # cover = the picture people see on the profile, as chosen (NULL = the usual moment), pictured = which one the JPG and
    # the thumb show by now. draft = the plan as changed in the editor and not saved yet. past = what earlier versions of
    # the video looked like and showed, so that a new one looks different, and the last version of a deleted one.
    "videos": {
        "id": "TEXT PRIMARY KEY", "song_id": "TEXT", "batch_id": "TEXT", "n": "INTEGER", "status": "TEXT",
        "error": "TEXT", "hook": "TEXT", "captions": "json", "edited": "json", "plan": "json", "seed": "INTEGER",
        "rev": "INTEGER", "path": "TEXT", "thumb": "TEXT", "duration": "REAL", "bars": "INTEGER", "kind": "TEXT",
        "deleted": "bool", "created": "TEXT", "cover": "json", "pictured": "TEXT", "draft": "json", "past": "json",
    },
    # at = when it should go out (NULL = right away). title and caption are copied at approval: what was
    # approved is what gets posted. resume = how far an upload got, so a crash never posts twice.
    "posts": {
        "id": "TEXT PRIMARY KEY", "video_id": "TEXT", "platform": "TEXT", "route": "TEXT", "status": "TEXT",
        "at": "TEXT", "title": "TEXT", "caption": "TEXT", "options": "json", "idem_key": "TEXT", "resume": "json",
        "remote_id": "TEXT", "url": "TEXT", "detail": "TEXT", "extra": "json", "tries": "INTEGER",
        "next_try": "TEXT", "cancel": "bool", "uploaded": "TEXT", "seq": "INTEGER", "created": "TEXT",
    },
    "settings": {"key": "TEXT PRIMARY KEY", "value": "json"},
    "events": {"id": "INTEGER PRIMARY KEY", "at": "TEXT", "kind": "TEXT", "ref": "TEXT", "text": "TEXT"},
}

# The database itself refuses a second live post of one video on one platform, whatever the code above it does.
INDEXES = """
CREATE UNIQUE INDEX IF NOT EXISTS one_live_post ON posts(video_id, platform)
    WHERE status NOT IN ('cancelled', 'failed');
CREATE INDEX IF NOT EXISTS posts_status ON posts(status);
CREATE INDEX IF NOT EXISTS videos_status ON videos(status);
"""

KEEP_EVENTS = 2000


def new_id() -> str:
    return secrets.token_hex(8)


def iso(when: datetime) -> str:
    """UTC with a fixed number of digits, so text order in the database is time order."""
    return when.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def parse_iso(text: str | None) -> datetime | None:
    return datetime.fromisoformat(text.replace("Z", "+00:00")) if text else None


class Store:
    def __init__(self, path: str | Path):
        self._lock = threading.RLock()
        self._depth = 0
        self._db = sqlite3.connect(str(path), check_same_thread=False, isolation_level=None, timeout=15)
        self._db.row_factory = sqlite3.Row
        # FULL: once `save` returns, "about to publish" is really on disk, even through a power cut.
        for pragma in ("journal_mode=WAL", "synchronous=FULL", "fullfsync=1", "busy_timeout=15000"):
            self._db.execute(f"PRAGMA {pragma}")
        with self.tx():
            for table, columns in TABLES.items():
                spec = ", ".join(f"{name} {_sql_type(kind)}" for name, kind in columns.items())
                self._db.execute(f"CREATE TABLE IF NOT EXISTS {table} ({spec})")
                have = {row["name"] for row in self._db.execute(f"PRAGMA table_info({table})")}
                for name in columns.keys() - have:  # a database made by an older version
                    self._db.execute(f"ALTER TABLE {table} ADD COLUMN {name} {_sql_type(columns[name])}")
            for statement in INDEXES.split(";"):
                self._db.execute(statement)

    def close(self) -> None:
        with self._lock:
            self._db.close()

    @contextmanager
    def tx(self):
        """All or nothing. Other threads wait, so "check, then write" inside is safe."""
        with self._lock:
            if self._depth == 0:
                self._db.execute("BEGIN IMMEDIATE")
            self._depth += 1
            try:
                yield self
            except BaseException:
                self._depth -= 1
                if self._depth == 0 and self._db.in_transaction:  # a full disk has ended it already
                    self._db.execute("ROLLBACK")
                raise
            self._depth -= 1
            if self._depth == 0:
                self._db.execute("COMMIT")

    # rows

    def rows(self, table: str, where: str = "1", args: tuple = (), order: str = "rowid", only: tuple = ("*",)) -> list[dict]:
        """only: these columns. A plan is long, and reading 300 of them takes a while."""
        with self._lock:
            found = self._db.execute(f"SELECT {', '.join(only)} FROM {table} WHERE {where} ORDER BY {order}", args).fetchall()
        return [_decode(table, row) for row in found]

    def get(self, table: str, row_id: str) -> dict | None:
        found = self.rows(table, "id = ?", (row_id,))
        return found[0] if found else None

    def count(self, table: str, where: str = "1", args: tuple = ()) -> int:
        with self._lock:
            return self._db.execute(f"SELECT COUNT(*) FROM {table} WHERE {where}", args).fetchone()[0]

    def insert(self, table: str, **values) -> dict:
        names = ", ".join(values)
        marks = ", ".join("?" * len(values))
        with self.tx():
            self._db.execute(f"INSERT INTO {table} ({names}) VALUES ({marks})", _encode(table, values))
        return values

    def update(self, table: str, row_id: str, **values) -> None:
        self.swap(table, row_id, {}, **values)

    def swap(self, table: str, row_id: str, expect: dict, **values) -> bool:
        """Change the row only if it still looks as expected. A tuple means "any of these"."""
        tests, args = ["id = ?"], [row_id]
        for name, want in expect.items():
            options = want if isinstance(want, tuple) else (want,)
            tests.append(f"{name} IN ({', '.join('?' * len(options))})")
            args += options
        names = ", ".join(f"{name} = ?" for name in values)
        with self.tx():
            done = self._db.execute(
                f"UPDATE {table} SET {names} WHERE {' AND '.join(tests)}", [*_encode(table, values), *args]
            )
            return done.rowcount == 1

    # settings and the diary

    def setting(self, key: str, default=None):
        found = self.rows("settings", "key = ?", (key,))
        return found[0]["value"] if found else default

    def settings(self) -> dict:
        return {row["key"]: row["value"] for row in self.rows("settings")}

    def set_setting(self, key: str, value) -> None:
        with self.tx():
            self._db.execute(
                "INSERT INTO settings (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (key, json.dumps(value)),
            )

    def event(self, kind: str, ref: str, text: str = "") -> None:
        with self.tx():
            self.insert("events", at=iso(datetime.now(timezone.utc)), kind=kind, ref=ref, text=text)
            self._db.execute("DELETE FROM events WHERE id <= (SELECT MAX(id) FROM events) - ?", (KEEP_EVENTS,))


def _sql_type(kind: str) -> str:
    return {"json": "TEXT", "bool": "INTEGER NOT NULL DEFAULT 0"}.get(kind, kind)


def _encode(table: str, values: dict) -> list:
    kinds = TABLES[table]
    return [
        json.dumps(v) if kinds[k] == "json" and v is not None else int(v) if kinds[k] == "bool" else v
        for k, v in values.items()
    ]


def _decode(table: str, row: sqlite3.Row) -> dict:
    out = {}
    for name in row.keys():
        kind, value = TABLES[table].get(name), row[name]
        if kind == "json" and value is not None:
            value = json.loads(value)
        elif kind == "bool":
            value = bool(value)
        out[name] = value
    return out
