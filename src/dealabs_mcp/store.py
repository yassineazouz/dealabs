"""Local memory: every deal the server has seen, and the user's alerts, in a SQLite file.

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

from .errors import InvalidInput, NotFound, StoreError
from .models import Alert, Criteria, Deal, PastDeal, PricePoint
from .text import fold, words

SCHEMA_VERSION = 1
RETENTION = timedelta(days=365)
BUSY_SECONDS = 5
MAX_ALERTS = 10  # each may cost a request per check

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
CREATE TABLE IF NOT EXISTS alerts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    criteria TEXT NOT NULL,      -- the Criteria as JSON
    created_at INTEGER NOT NULL,
    last_checked INTEGER,
    paused INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS alert_hits ( -- deals the user already knows about
    alert_id INTEGER NOT NULL REFERENCES alerts (id) ON DELETE CASCADE,
    deal_id TEXT NOT NULL,
    found_at INTEGER NOT NULL,
    PRIMARY KEY (alert_id, deal_id)
) WITHOUT ROWID;
"""
_TABLES = {"deals", "prices", "deal_groups", "alerts", "alert_hits"}
# Columns added since, which older copies of the server do not read.
_COLUMNS = {"alerts": {"paused": "INTEGER NOT NULL DEFAULT 0"}}
_ALERT_COLUMNS = "id, name, criteria, created_at, last_checked, paused"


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
        # Tables added since do not change the version: older copies of the server ignore them.
        tables = {name for (name,) in db.execute("SELECT name FROM sqlite_master")}
        if version < SCHEMA_VERSION or not _TABLES <= tables:
            # Several processes may get here at once. Not in WAL mode: switching to it does not
            # wait for the others, so some would fail.
            db.executescript(
                f"BEGIN IMMEDIATE; {_SCHEMA} PRAGMA user_version = {SCHEMA_VERSION}; COMMIT;"
            )
        for table, columns in _COLUMNS.items():
            if columns.keys() - _columns(db, table):
                db.execute("BEGIN IMMEDIATE")
                try:
                    # Read again: another process may have added them meanwhile.
                    for name in columns.keys() - _columns(db, table):
                        db.execute(f"ALTER TABLE {table} ADD COLUMN {name} {columns[name]}")
                    db.commit()
                except BaseException:
                    db.rollback()
                    raise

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

    def get(self, deal_id: str) -> PastDeal | None:
        with self._transaction() as db:
            row = db.execute(
                "SELECT data, first_seen, last_seen FROM deals WHERE id = ?", (deal_id,)
            ).fetchone()
        if row is None:
            return None
        found = _past_deals([row])
        return found[0] if found else None

    def search(self, since: datetime, query: str = "", group: str | None = None) -> list[PastDeal]:
        """Deals seen since a date whose text contains every word of the query."""
        sql = "SELECT data, first_seen, last_seen FROM deals WHERE last_seen >= ?"
        parameters: list[Any] = [int(since.timestamp())]
        for word in words(query):
            sql += " AND instr(search, ?) > 0"
            parameters.append(word)
        if group:
            sql += " AND id IN (SELECT deal_id FROM deal_groups WHERE slug = ?)"
            parameters.append(group)
        with self._transaction() as db:
            return _past_deals(db.execute(sql, parameters))

    def prices(self, deal_id: str) -> list[PricePoint]:
        with self._transaction() as db:
            rows = db.execute(
                "SELECT seen_at, price FROM prices WHERE deal_id = ? ORDER BY seen_at", (deal_id,)
            ).fetchall()
        return [PricePoint(seen_at=_time(seen_at), price=price) for seen_at, price in rows]

    def price_changed(
        self, since: datetime, query: str = "", group: str | None = None
    ) -> list[PastDeal]:
        """Deals seen since a date that have at least two recorded prices."""
        sql = (
            "SELECT data, first_seen, last_seen FROM deals WHERE last_seen >= ? "
            "AND id IN (SELECT deal_id FROM prices GROUP BY deal_id HAVING count(*) >= 2)"
        )
        parameters: list[Any] = [int(since.timestamp())]
        for word in words(query):
            sql += " AND instr(search, ?) > 0"
            parameters.append(word)
        if group:
            sql += " AND id IN (SELECT deal_id FROM deal_groups WHERE slug = ?)"
            parameters.append(group)
        with self._transaction() as db:
            deals = _past_deals(db.execute(sql, parameters))
            for deal in deals:
                rows = db.execute(
                    "SELECT seen_at, price FROM prices WHERE deal_id = ? ORDER BY seen_at",
                    (deal.id,),
                ).fetchall()
                deal.price_history = [
                    PricePoint(seen_at=_time(seen_at), price=price) for seen_at, price in rows
                ]
        return deals

    def stats(self) -> Stats:
        with self._transaction() as db:
            count, since = db.execute("SELECT count(*), min(first_seen) FROM deals").fetchone()
        return Stats(count, _time(since) if count else None)

    # --- alerts ---

    def add_alert(
        self, name: str, criteria: Criteria, created_at: datetime, known: Iterable[str] = ()
    ) -> Alert:
        """Save an alert. Deals whose IDs are known do not count as new for it."""
        now = int(created_at.timestamp())
        with self._transaction() as db:
            db.execute("BEGIN IMMEDIATE")
            if db.execute("SELECT count(*) FROM alerts").fetchone()[0] >= MAX_ALERTS:
                raise InvalidInput(f"There are already {MAX_ALERTS} alerts: delete one first.")
            alert_id = db.execute(
                "INSERT INTO alerts (name, criteria, created_at) VALUES (?, ?, ?)",
                (name, criteria.model_dump_json(exclude_none=True), now),
            ).lastrowid
            db.executemany(
                "INSERT OR IGNORE INTO alert_hits VALUES (?, ?, ?)",
                [(alert_id, deal_id, now) for deal_id in known],
            )
        return Alert(id=alert_id, name=name, criteria=criteria, created_at=_time(now))

    def alerts(self) -> list[Alert]:
        with self._transaction() as db:
            rows = db.execute(f"SELECT {_ALERT_COLUMNS} FROM alerts ORDER BY id").fetchall()
        return [self._alert(row) for row in rows]

    def alert(self, alert_id: int) -> Alert:
        with self._transaction() as db:
            row = db.execute(
                f"SELECT {_ALERT_COLUMNS} FROM alerts WHERE id = ?", (alert_id,)
            ).fetchone()
        if row is None:
            raise NotFound(f"There is no alert {alert_id}.")
        return self._alert(row)

    def _alert(self, row: tuple[Any, ...]) -> Alert:
        alert_id, name, criteria, created_at, last_checked, paused = row
        try:
            return Alert(
                id=alert_id,
                name=name,
                criteria=Criteria.model_validate_json(criteria),
                created_at=_time(created_at),
                last_checked=None if last_checked is None else _time(last_checked),
                paused=bool(paused),
            )
        except ValidationError as error:
            raise StoreError(f"An alert in {self.path} cannot be read.") from error

    def update_alert(
        self,
        alert_id: int,
        name: str,
        criteria: Criteria,
        paused: bool,
        updated_at: datetime,
        known: Iterable[str] = (),
        restart: bool = False,
    ) -> Alert:
        """Change an alert. Deals whose IDs are known do not count as new for it.

        Set restart to look for new deals only from updated_at on.
        """
        now = int(updated_at.timestamp())
        with self._transaction() as db:
            db.execute("BEGIN IMMEDIATE")
            updated = db.execute(
                "UPDATE alerts SET name = ?, criteria = ?, paused = ?, "
                "last_checked = CASE WHEN ? THEN ? ELSE last_checked END WHERE id = ?",
                (name, criteria.model_dump_json(exclude_none=True), paused, restart, now, alert_id),
            ).rowcount
            if not updated:
                raise NotFound(f"There is no alert {alert_id}.")
            db.executemany(
                "INSERT OR IGNORE INTO alert_hits VALUES (?, ?, ?)",
                [(alert_id, deal_id, now) for deal_id in known],
            )
        return self.alert(alert_id)

    def delete_alert(self, alert_id: int) -> None:
        with self._transaction() as db:
            if not db.execute("DELETE FROM alerts WHERE id = ?", (alert_id,)).rowcount:
                raise NotFound(f"There is no alert {alert_id}.")

    def alert_hits(self, alert_id: int) -> set[str]:
        """IDs of the deals already found for an alert."""
        with self._transaction() as db:
            rows = db.execute("SELECT deal_id FROM alert_hits WHERE alert_id = ?", (alert_id,))
            return {deal_id for (deal_id,) in rows}

    def alert_deals(self, alert_id: int, limit: int) -> list[PastDeal]:
        """The latest deals found for an alert."""
        with self._transaction() as db:
            return _past_deals(
                db.execute(
                    "SELECT data, first_seen, last_seen FROM deals "
                    "JOIN alert_hits ON deal_id = deals.id WHERE alert_id = ? "
                    "ORDER BY found_at DESC, first_seen DESC LIMIT ?",
                    (alert_id, limit),
                )
            )

    def add_alert_hits(self, alert_id: int, deal_ids: Iterable[str], found_at: datetime) -> None:
        now = int(found_at.timestamp())
        with self._transaction() as db:
            db.executemany(  # nothing if the alert was deleted meanwhile
                "INSERT OR IGNORE INTO alert_hits SELECT id, ?, ? FROM alerts WHERE id = ?",
                [(deal_id, now, alert_id) for deal_id in deal_ids],
            )

    def mark_checked(self, alert_id: int, checked_at: datetime) -> None:
        with self._transaction() as db:
            db.execute(
                "UPDATE alerts SET last_checked = ? WHERE id = ?",
                (int(checked_at.timestamp()), alert_id),
            )


def _columns(db: sqlite3.Connection, table: str) -> set[str]:
    return {row[1] for row in db.execute(f"PRAGMA table_info({table})")}


def _past_deals(rows: Iterable[tuple[str, int, int]]) -> list[PastDeal]:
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
