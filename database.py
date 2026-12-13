"""SQLite schema and connection management."""

import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterator

from config import (
    DATABASE_PATH,
    DEFAULT_NEXT_CUSTOMER_NUMBER,
    DEFAULT_DISPLAY_TITLE,
    DEFAULT_SOUND_ENABLED,
    FIRST_STALL,
    LEGACY_DEFAULT_DISPLAY_TITLE,
    LAST_STALL,
    PREVIOUS_DEFAULT_DISPLAY_TITLE,
    STALL_COUNT,
)


class Database:
    """Create and access the local queue database."""

    def __init__(self, path: str | Path = DATABASE_PATH) -> None:
        """Create a database manager for the supplied SQLite file."""
        self._uri = str(path) == ":memory:"
        self.path = (
            f"file:queue_system_{id(self)}?mode=memory&cache=shared"
            if self._uri
            else Path(path)
        )
        self._keeper: sqlite3.Connection | None = self.connect() if self._uri else None
        if not self._uri:
            self.path.parent.mkdir(parents=True, exist_ok=True)
        self.initialize()

    def connect(self) -> sqlite3.Connection:
        """Open a configured SQLite connection."""
        connection = sqlite3.connect(str(self.path), timeout=5.0, uri=self._uri)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("PRAGMA busy_timeout = 5000")
        return connection

    @contextmanager
    def connection(self) -> Iterator[sqlite3.Connection]:
        """Open a connection for reads and close it after use."""
        connection = self.connect()
        try:
            yield connection
        finally:
            connection.close()

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        """Run statements atomically using an immediate write transaction."""
        connection = self.connect()
        try:
            connection.execute("BEGIN IMMEDIATE")
            yield connection
            connection.commit()
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()

    def initialize(self) -> None:
        """Create tables and seed the configured idle stalls."""
        with self.connection() as connection:
            connection.execute("PRAGMA journal_mode = WAL")
            connection.executescript(
                f"""
                CREATE TABLE IF NOT EXISTS stalls (
                    id INTEGER PRIMARY KEY CHECK (id BETWEEN {FIRST_STALL} AND {LAST_STALL}),
                    customer_id TEXT UNIQUE,
                    status TEXT NOT NULL DEFAULT 'idle'
                        CHECK (status IN ('idle', 'serving')),
                    last_called_at TEXT
                );
                CREATE TABLE IF NOT EXISTS stall_customers (
                    customer_id TEXT PRIMARY KEY,
                    stall_id INTEGER NOT NULL REFERENCES stalls(id) ON DELETE CASCADE,
                    assigned_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS waiting (
                    customer_id TEXT PRIMARY KEY,
                    added_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS missed (
                    customer_id TEXT PRIMARY KEY,
                    missed_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS settings (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                );
                """
            )
            connection.execute("BEGIN IMMEDIATE")
            self._migrate_stall_count(connection)
            connection.executemany(
                """
                INSERT OR IGNORE INTO stalls (id, customer_id, status, last_called_at)
                VALUES (?, NULL, 'idle', NULL)
                """,
                ((stall_id,) for stall_id in range(FIRST_STALL, LAST_STALL + 1)),
            )
            connection.execute(
                """
                INSERT OR IGNORE INTO stall_customers (customer_id, stall_id, assigned_at)
                SELECT customer_id, id, COALESCE(last_called_at, ?)
                FROM stalls WHERE customer_id IS NOT NULL
                """,
                (datetime.now(timezone.utc).isoformat(),),
            )
            connection.execute(
                "INSERT OR IGNORE INTO settings (key, value) VALUES (?, ?)",
                ("display_title", DEFAULT_DISPLAY_TITLE),
            )
            connection.execute(
                """
                UPDATE settings SET value = ?
                WHERE key = 'display_title' AND value IN (?, ?)
                """,
                (
                    DEFAULT_DISPLAY_TITLE,
                    LEGACY_DEFAULT_DISPLAY_TITLE,
                    PREVIOUS_DEFAULT_DISPLAY_TITLE,
                ),
            )
            connection.execute(
                "INSERT OR IGNORE INTO settings (key, value) VALUES (?, ?)",
                ("sound_enabled", str(DEFAULT_SOUND_ENABLED).lower()),
            )
            connection.execute(
                "INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)",
                ("stall_count", str(STALL_COUNT)),
            )
            connection.execute(
                "INSERT OR IGNORE INTO settings (key, value) VALUES (?, ?)",
                ("next_customer_number", str(DEFAULT_NEXT_CUSTOMER_NUMBER)),
            )
            connection.commit()

    def _migrate_stall_count(self, connection: sqlite3.Connection) -> None:
        """Rebuild the stall table when its persisted range differs from configuration."""
        schema = connection.execute(
            "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'stalls'"
        ).fetchone()
        if schema is None:
            return
        normalized_schema = " ".join(schema["sql"].upper().split())
        configured_range = f"BETWEEN {FIRST_STALL} AND {LAST_STALL}"
        if configured_range in normalized_schema:
            return

        removed_stalls = connection.execute(
            "SELECT customer_id, last_called_at FROM stalls WHERE id > ?",
            (LAST_STALL,),
        ).fetchall()
        migration_time = datetime.now(timezone.utc).isoformat()
        for stall in removed_stalls:
            customer_id = stall["customer_id"]
            if customer_id is None:
                continue
            existing = connection.execute(
                """
                SELECT 1 FROM waiting WHERE customer_id = ?
                UNION SELECT 1 FROM missed WHERE customer_id = ?
                UNION SELECT 1 FROM stalls
                    WHERE id <= ? AND customer_id = ?
                LIMIT 1
                """,
                (customer_id, customer_id, LAST_STALL, customer_id),
            ).fetchone()
            if existing is None:
                connection.execute(
                    "INSERT INTO waiting (customer_id, added_at) VALUES (?, ?)",
                    (customer_id, stall["last_called_at"] or migration_time),
                )

        connection.execute(
            f"""
            CREATE TABLE stalls_reconfigured (
                id INTEGER PRIMARY KEY CHECK (id BETWEEN {FIRST_STALL} AND {LAST_STALL}),
                customer_id TEXT UNIQUE,
                status TEXT NOT NULL DEFAULT 'idle'
                    CHECK (status IN ('idle', 'serving')),
                last_called_at TEXT
            )
            """
        )
        connection.execute(
            f"""
            INSERT INTO stalls_reconfigured (id, customer_id, status, last_called_at)
            SELECT id, customer_id, status, last_called_at
            FROM stalls
            WHERE id BETWEEN {FIRST_STALL} AND {LAST_STALL}
            """
        )
        connection.execute("DROP TABLE stalls")
        connection.execute("ALTER TABLE stalls_reconfigured RENAME TO stalls")
        highlighted = connection.execute(
            "SELECT value FROM settings WHERE key = 'highlighted_stall'"
        ).fetchone()
        if highlighted is not None:
            try:
                highlighted_stall = int(highlighted["value"])
            except ValueError:
                highlighted_stall = None
            if highlighted_stall is not None and highlighted_stall > LAST_STALL:
                connection.execute(
                    "UPDATE settings SET value = 'none' WHERE key = 'highlighted_stall'"
                )
