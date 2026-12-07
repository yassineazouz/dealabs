"""Local memory: every deal the server has seen, in a SQLite file on this machine.

Several processes may share the file, so each operation opens its own connection. Descriptions are
not kept, only what is needed to find a deal again and follow its price.
"""

import json
import os
import sqlite3
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from .errors import StoreError
from .models import Deal, PastDeal, PricePoint
from .text import fold

SCHEMA_VERSION = 1
RETENTION = timedelta(days=365)
BUSY_SECONDS = 5

_STORED_FIELDS = set(Deal.model_fields) - {"summary", "last_seen"}
_SCHEMA = """
CREATE TABLE IF NOT EXISTS deals (
    id TEXT PRIMARY KEY,
    data TEXT NOT NULL,          -- the Deal as JSON
    search TEXT NOT NULL,        -- folded title, merchant and group
    first_seen INTEGER NOT NULL, -- Unix seconds
    last_seen INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS deals_last_seen ON deals (last_seen);
CREATE TABLE IF NOT EXISTS prices (
    deal_id TEXT NOT NULL REFERENCES deals (id) ON DELETE CASCADE,
    seen_at INTEGER NOT NULL,
    price REAL NOT NULL,
    PRIMARY KEY (deal_id, seen_at)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS deal_groups (
    deal_id TEXT NOT NULL REFERENCES deals (id) ON DELETE CASCADE,
    slug TEXT NOT NULL,
    PRIMARY KEY (deal_id, slug)
) WITHOUT ROWID;
"""


@dataclass(frozen=True)
class Stats:
    deals: int
    since: datetime | None


def default_path() -> Path:
    if path := os.environ.get("DEALABS_MCP_DB"):
        return Path(path).expanduser()
    data = os.environ.get("XDG_DATA_HOME") or "~/.local/share"
    return Path(data).expanduser() / "dealabs-mcp" / "deals.db"


def _time(seconds: int) -> datetime:
    return datetime.fromtimestamp(seconds, tz=timezone.utc)


class DealStore:
    def __init__(self, path: Path) -> None:
        self.path = path

    @contextmanager
    def _transaction(self) -> Iterator[sqlite3.Connection]:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            db = sqlite3.connect(self.path, timeout=BUSY_SECONDS)
            try:
                db.execute("PRAGMA foreign_keys = ON")
                self._prepare(db)
                with db:  # commits, or rolls back on an exception
                    yield db
            finally:
                db.close()
        except (sqlite3.Error, OSError) as error:
            raise StoreError(f"The deal memory at {self.path} is unavailable: {error}") from error

    def _prepare(self, db: sqlite3.Connection) -> None:
        version = db.execute("PRAGMA user_version").fetchone()[0]
        if version > SCHEMA_VERSION:
            raise StoreError(
                f"The deal memory at {self.path} needs a newer version of this server."
            )
        if version < SCHEMA_VERSION:
            # Several processes may get here at once. Not in WAL mode: switching to it does not
            # wait for the others, so some would fail.
            db.executescript(
                f"BEGIN IMMEDIATE; {_SCHEMA} PRAGMA user_version = {SCHEMA_VERSION}; COMMIT;"
            )

    def record(
        self,
        deals: Iterable[Deal],
        seen_at: datetime,
        group: str | None = None,
        partial: bool = False,
    ) -> int:
        """Save deals as they were at seen_at and return how many are new.

        Set partial for sources such as RSS that leave fields out: what is already known is kept.
        """
        now, new = int(seen_at.timestamp()), 0
        with self._transaction() as db:
            db.execute("BEGIN IMMEDIATE")
            cutoff = now - int(RETENTION.total_seconds())
            db.execute("DELETE FROM deals WHERE last_seen < ?", (cutoff,))
            for deal in deals:
                new += self._record_one(db, deal, now, partial)
                if group:
                    db.execute("INSERT OR IGNORE INTO deal_groups VALUES (?, ?)", (deal.id, group))
        return new

    @staticmethod
    def _record_one(db: sqlite3.Connection, deal: Deal, now: int, partial: bool) -> bool:
        row = db.execute("SELECT data, last_seen FROM deals WHERE id = ?", (deal.id,)).fetchone()
        if row and row[1] >= now:
            return False  # a cached page: what is stored is as recent
        data = deal.model_dump(mode="json", include=_STORED_FIELDS)
        if row and partial:
            known = deal.model_dump(
                mode="json", include=_STORED_FIELDS, exclude_unset=True, exclude_none=True
            )
            data = {**json.loads(row[0]), **known}
        search = fold(" ".join(filter(None, [data["title"], data["merchant"], data["group"]])))
        db.execute(
            "INSERT INTO deals (id, data, search, first_seen, last_seen) VALUES (?, ?, ?, ?, ?) "
            "ON CONFLICT (id) DO UPDATE SET "
            "data = excluded.data, search = excluded.search, last_seen = excluded.last_seen",
            (deal.id, json.dumps(data, ensure_ascii=False), search, now, now),
        )
        if deal.price is not None:
            last = db.execute(
                "SELECT price FROM prices WHERE deal_id = ? ORDER BY seen_at DESC LIMIT 1",
                (deal.id,),
            ).fetchone()
            if last is None or last[0] != deal.price:
                db.execute("INSERT INTO prices VALUES (?, ?, ?)", (deal.id, now, deal.price))
        return row is None

    def mark_expired(self, deal_id: str) -> None:
        with self._transaction() as db:
            row = db.execute("SELECT data FROM deals WHERE id = ?", (deal_id,)).fetchone()
            if row:
                data = json.dumps({**json.loads(row[0]), "expired": True}, ensure_ascii=False)
                db.execute("UPDATE deals SET data = ? WHERE id = ?", (data, deal_id))

    def search(self, since: datetime, query: str = "", group: str | None = None) -> list[PastDeal]:
        """Deals seen since a date whose text contains every word of the query."""
        sql = "SELECT data, first_seen, last_seen FROM deals WHERE last_seen >= ?"
        parameters: list[Any] = [int(since.timestamp())]
        for word in fold(query).split():
            sql += " AND instr(search, ?) > 0"
            parameters.append(word)
        if group:
            sql += " AND id IN (SELECT deal_id FROM deal_groups WHERE slug = ?)"
            parameters.append(group)
        with self._transaction() as db:
            rows = db.execute(sql, parameters).fetchall()
        deals = []
        for data, first_seen, last_seen in rows:
            try:
                deals.append(
                    PastDeal(
                        **json.loads(data), first_seen=_time(first_seen), last_seen=_time(last_seen)
                    )
                )
            except (ValueError, TypeError, ValidationError):
                continue  # one bad row must not hide the others
        return deals

    def prices(self, deal_id: str) -> list[PricePoint]:
        with self._transaction() as db:
            rows = db.execute(
                "SELECT seen_at, price FROM prices WHERE deal_id = ? ORDER BY seen_at", (deal_id,)
            ).fetchall()
        return [PricePoint(seen_at=_time(seen_at), price=price) for seen_at, price in rows]

    def stats(self) -> Stats:
        with self._transaction() as db:
            count, since = db.execute("SELECT count(*), min(first_seen) FROM deals").fetchone()
        return Stats(count, _time(since) if count else None)
