"""Queue business rules backed by SQLite, independent of any GUI toolkit."""

import hashlib
import re
import secrets
from dataclasses import dataclass
from datetime import datetime, timezone
from sqlite3 import Connection
from typing import Callable, Sequence

from config import (
    ADMIN_PASSWORD,
    ADMIN_USERNAME,
    CUSTOMER_ID_PATTERN,
    DEFAULT_NEXT_CUSTOMER_NUMBER,
    DEFAULT_DISPLAY_TITLE,
    FIRST_STALL,
    LAST_STALL,
    MAX_CUSTOMER_NUMBER,
    MIN_CUSTOMER_NUMBER,
    PASSWORD_HASH_ITERATIONS,
    STALL_COUNT,
)
from database import Database


class QueueError(Exception):
    """Base class for expected queue operation failures."""


class InvalidCustomerIdError(QueueError):
    """Raised when a customer ID does not match the supported format."""


class DuplicateCustomerError(QueueError):
    """Raised when a customer already exists in the queue system."""


class OccupiedStallError(QueueError):
    """Raised when an occupied stall would be replaced without confirmation."""


class EmptyStallError(QueueError):
    """Raised when an operation requires a customer in the selected stall."""


class MissingCustomerError(QueueError):
    """Raised when a requested queue item no longer exists."""


@dataclass(frozen=True)
class StallRecord:
    """Current state for one service stall."""

    stall_id: int
    customer_id: str | None
    status: str
    last_called_at: str | None
    customer_ids: tuple[str, ...] = ()


@dataclass(frozen=True)
class WaitingRecord:
    """A queued customer and the time they joined the waiting list."""

    customer_id: str
    added_at: str


@dataclass(frozen=True)
class MissedRecord:
    """A customer who was marked as having missed their call."""

    customer_id: str
    missed_at: str


@dataclass(frozen=True)
class QueueSnapshot:
    """Immutable view of queue state used by the user interfaces."""

    stalls: tuple[StallRecord, ...]
    waiting: tuple[WaitingRecord, ...]
    missed: tuple[MissedRecord, ...]
    display_title: str
    sound_enabled: bool
    highlighted_stall: int | None


class QueueService:
    """Validate and mutate queue state in atomic SQLite transactions."""

    def __init__(self, database: Database | None = None) -> None:
        """Initialize queue storage and seed credentials if needed."""
        self.database = database or Database()
        self._observers: set[Callable[[QueueSnapshot], None]] = set()
        self._ensure_credentials()

    def subscribe(self, callback: Callable[[QueueSnapshot], None]) -> Callable[[], None]:
        """Register a state observer and return a function that unsubscribes it."""
        self._observers.add(callback)

        def unsubscribe() -> None:
            """Remove this observer from future state notifications."""
            self._observers.discard(callback)

        return unsubscribe

    def get_snapshot(self) -> QueueSnapshot:
        """Return the current persisted queue and display settings."""
        with self.database.connection() as connection:
            customers_by_stall: dict[int, list[str]] = {}
            for row in connection.execute(
                """
                SELECT stall_id, customer_id FROM stall_customers
                ORDER BY rowid
                """
            ):
                customers_by_stall.setdefault(row["stall_id"], []).append(
                    row["customer_id"]
                )
            stalls = tuple(
                StallRecord(
                    stall_id=row["id"],
                    customer_id=(
                        customers_by_stall[row["id"]][0]
                        if customers_by_stall.get(row["id"])
                        else row["customer_id"]
                    ),
                    status=row["status"],
                    last_called_at=row["last_called_at"],
                    customer_ids=tuple(
                        customers_by_stall.get(
                            row["id"], [row["customer_id"]] if row["customer_id"] else []
                        )
                    ),
                )
                for row in connection.execute("SELECT * FROM stalls ORDER BY id")
            )
            waiting = tuple(
                WaitingRecord(row["customer_id"], row["added_at"])
                for row in connection.execute(
                    "SELECT customer_id, added_at FROM waiting ORDER BY added_at, customer_id"
                )
            )
            missed = tuple(
                MissedRecord(row["customer_id"], row["missed_at"])
                for row in connection.execute(
                    "SELECT customer_id, missed_at FROM missed ORDER BY missed_at, customer_id"
                )
            )
            settings = {
                row["key"]: row["value"]
                for row in connection.execute(
                    "SELECT key, value FROM settings WHERE key IN "
                    "('display_title', 'sound_enabled', 'highlighted_stall')"
                )
            }
        latest_stall = max(
            (stall for stall in stalls if stall.customer_id and stall.last_called_at),
            key=lambda stall: (stall.last_called_at or "", stall.stall_id),
            default=None,
        )
        highlighted = settings.get("highlighted_stall")
        if highlighted == "none":
            highlighted_stall = None
        elif highlighted is not None:
            highlighted_stall = int(highlighted)
            if not any(
                stall.stall_id == highlighted_stall and stall.customer_id for stall in stalls
            ):
                highlighted_stall = None
        else:
            highlighted_stall = latest_stall.stall_id if latest_stall else None
        return QueueSnapshot(
            stalls=stalls,
            waiting=waiting,
            missed=missed,
            display_title=settings.get("display_title", DEFAULT_DISPLAY_TITLE),
            sound_enabled=settings.get("sound_enabled", "false") == "true",
            highlighted_stall=highlighted_stall,
        )

    def add_waiting(self, customer_id: str) -> QueueSnapshot:
        """Add a validated, unique customer to the waiting list."""
        customer_id = self._validate_customer_id(customer_id)
        with self.database.transaction() as connection:
            self._ensure_customer_available(connection, customer_id)
            connection.execute(
                "INSERT INTO waiting (customer_id, added_at) VALUES (?, ?)",
                (customer_id, self._now()),
            )
        return self._publish()

    def add_generated_customer(self) -> tuple[str, QueueSnapshot]:
        """Allocate the next available ID and add the customer to the waiting list."""
        with self.database.transaction() as connection:
            used_ids = {
                row["customer_id"]
                for row in connection.execute(
                    """
                    SELECT customer_id FROM stall_customers
                    UNION SELECT customer_id FROM waiting
                    UNION SELECT customer_id FROM missed
                    """
                )
            }
            if not used_ids:
                first_candidate = MIN_CUSTOMER_NUMBER
            else:
                setting = connection.execute(
                    "SELECT value FROM settings WHERE key = 'next_customer_number'"
                ).fetchone()
                try:
                    first_candidate = (
                        int(setting["value"])
                        if setting
                        else DEFAULT_NEXT_CUSTOMER_NUMBER
                    )
                except ValueError:
                    first_candidate = DEFAULT_NEXT_CUSTOMER_NUMBER
            first_candidate = min(
                max(first_candidate, MIN_CUSTOMER_NUMBER), MAX_CUSTOMER_NUMBER
            )
            number_range = MAX_CUSTOMER_NUMBER - MIN_CUSTOMER_NUMBER + 1
            customer_id = None
            allocated_number = first_candidate
            for offset in range(number_range):
                allocated_number = MIN_CUSTOMER_NUMBER + (
                    first_candidate - MIN_CUSTOMER_NUMBER + offset
                ) % number_range
                candidate = f"C{allocated_number:03d}"
                if candidate not in used_ids:
                    customer_id = candidate
                    break
            if customer_id is None:
                raise QueueError("All customer IDs from C001 to C999 are currently in use.")
            connection.execute(
                "INSERT INTO waiting (customer_id, added_at) VALUES (?, ?)",
                (customer_id, self._now()),
            )
            next_number = MIN_CUSTOMER_NUMBER + (
                allocated_number - MIN_CUSTOMER_NUMBER + 1
            ) % number_range
            connection.execute(
                "UPDATE settings SET value = ? WHERE key = 'next_customer_number'",
                (str(next_number),),
            )
        return customer_id, self._publish()

    def assign_customer(
        self, stall_id: int, customer_id: str, replace: bool = False
    ) -> QueueSnapshot:
        """Assign a customer to a stall, optionally queueing its previous customer."""
        customer_id = self._validate_customer_id(customer_id)
        self._validate_stall_id(stall_id)
        with self.database.transaction() as connection:
            self._ensure_customer_available(connection, customer_id, allowed_stall=stall_id)
            self._assign_in_transaction(connection, stall_id, customer_id, replace)
        return self._publish()

    def call_waiting(
        self, stall_id: int, customer_id: str, replace: bool = False
    ) -> QueueSnapshot:
        """Move a waiting customer to a stall atomically."""
        self._validate_stall_id(stall_id)
        customer_id = self._validate_customer_id(customer_id)
        with self.database.transaction() as connection:
            waiting = connection.execute(
                "SELECT 1 FROM waiting WHERE customer_id = ?", (customer_id,)
            ).fetchone()
            if waiting is None:
                raise MissingCustomerError(f"{customer_id} is no longer waiting.")
            self._assign_in_transaction(
                connection, stall_id, customer_id, replace, from_waiting=True
            )
        return self._publish()

    def call_waiting_group(
        self, stall_id: int, customer_ids: Sequence[str]
    ) -> QueueSnapshot:
        """Atomically assign one or more waiting customers to the same stall."""
        self._validate_stall_id(stall_id)
        normalized_ids = tuple(self._validate_customer_id(item) for item in customer_ids)
        if not normalized_ids:
            raise QueueError("Select at least one customer to call.")
        if len(set(normalized_ids)) != len(normalized_ids):
            raise DuplicateCustomerError("A customer can only be selected once.")

        with self.database.transaction() as connection:
            for customer_id in normalized_ids:
                waiting = connection.execute(
                    "SELECT 1 FROM waiting WHERE customer_id = ?", (customer_id,)
                ).fetchone()
                if waiting is None:
                    raise MissingCustomerError(f"{customer_id} is no longer waiting.")

            now = self._now()
            connection.executemany(
                "DELETE FROM waiting WHERE customer_id = ?",
                ((customer_id,) for customer_id in normalized_ids),
            )
            connection.executemany(
                """
                INSERT INTO stall_customers (customer_id, stall_id, assigned_at)
                VALUES (?, ?, ?)
                """,
                ((customer_id, stall_id, now) for customer_id in normalized_ids),
            )
            connection.execute(
                """
                UPDATE stalls
                SET customer_id = COALESCE(customer_id, ?),
                    status = 'serving',
                    last_called_at = ?
                WHERE id = ?
                """,
                (normalized_ids[0], now, stall_id),
            )
            connection.execute(
                "INSERT OR REPLACE INTO settings (key, value) "
                "VALUES ('highlighted_stall', ?)",
                (str(stall_id),),
            )
        return self._publish()

    def recall_stall(self, stall_id: int) -> QueueSnapshot:
        """Refresh the selected stall's call time to highlight and announce it again."""
        self._validate_stall_id(stall_id)
        with self.database.transaction() as connection:
            row = connection.execute(
                "SELECT customer_id FROM stalls WHERE id = ?", (stall_id,)
            ).fetchone()
            if row is None or row["customer_id"] is None:
                raise EmptyStallError(f"Stall {stall_id} is idle.")
            connection.execute(
                "UPDATE stalls SET last_called_at = ? WHERE id = ?",
                (self._now(), stall_id),
            )
            connection.execute(
                "INSERT OR REPLACE INTO settings (key, value) VALUES ('highlighted_stall', ?)",
                (str(stall_id),),
            )
        return self._publish()

    def clear_stall(self, stall_id: int) -> QueueSnapshot:
        """Clear a stall and remove its customer from the active queue."""
        self._validate_stall_id(stall_id)
        with self.database.transaction() as connection:
            row = connection.execute(
                "SELECT customer_id FROM stalls WHERE id = ?", (stall_id,)
            ).fetchone()
            if row is None:
                raise MissingCustomerError(f"Stall {stall_id} does not exist.")
            if row["customer_id"] is None:
                raise EmptyStallError(f"Stall {stall_id} is already idle.")
            connection.execute(
                "DELETE FROM stall_customers WHERE stall_id = ?", (stall_id,)
            )
            connection.execute(
                """
                UPDATE stalls
                SET customer_id = NULL, status = 'idle', last_called_at = NULL
                WHERE id = ?
                """,
                (stall_id,),
            )
            connection.execute(
                "UPDATE settings SET value = 'none' "
                "WHERE key = 'highlighted_stall' AND value = ?",
                (str(stall_id),),
            )
            self._reset_customer_number_if_empty(connection)
        return self._publish()

    def mark_missed(self, stall_id: int) -> QueueSnapshot:
        """Move every customer at a stall to the missed list and clear the stall."""
        self._validate_stall_id(stall_id)
        with self.database.transaction() as connection:
            customers = connection.execute(
                "SELECT customer_id FROM stall_customers WHERE stall_id = ?",
                (stall_id,),
            ).fetchall()
            if not customers:
                raise EmptyStallError(f"Stall {stall_id} is idle.")
            missed_at = self._now()
            connection.executemany(
                "INSERT INTO missed (customer_id, missed_at) VALUES (?, ?)",
                ((row["customer_id"], missed_at) for row in customers),
            )
            connection.execute(
                "DELETE FROM stall_customers WHERE stall_id = ?", (stall_id,)
            )
            connection.execute(
                """
                UPDATE stalls
                SET customer_id = NULL, status = 'idle', last_called_at = NULL
                WHERE id = ?
                """,
                (stall_id,),
            )
            connection.execute(
                "UPDATE settings SET value = 'none' "
                "WHERE key = 'highlighted_stall' AND value = ?",
                (str(stall_id),),
            )
        return self._publish()

    def recall_missed(
        self, customer_id: str, stall_id: int, replace: bool = False
    ) -> QueueSnapshot:
        """Move a missed customer to a selected stall in one transaction."""
        customer_id = self._validate_customer_id(customer_id)
        self._validate_stall_id(stall_id)
        with self.database.transaction() as connection:
            if connection.execute(
                "SELECT 1 FROM missed WHERE customer_id = ?", (customer_id,)
            ).fetchone() is None:
                raise MissingCustomerError(f"{customer_id} is no longer in the missed list.")
            self._assign_in_transaction(
                connection,
                stall_id,
                customer_id,
                replace,
                from_missed=True,
                append=not replace,
            )
        return self._publish()

    def remove_missed(self, customer_id: str) -> QueueSnapshot:
        """Permanently remove a customer from the missed list."""
        customer_id = self._validate_customer_id(customer_id)
        with self.database.transaction() as connection:
            cursor = connection.execute(
                "DELETE FROM missed WHERE customer_id = ?", (customer_id,)
            )
            if cursor.rowcount == 0:
                raise MissingCustomerError(f"{customer_id} is no longer in the missed list.")
            self._reset_customer_number_if_empty(connection)
        return self._publish()

    def reset_queue(self) -> QueueSnapshot:
        """Clear every queue location and restart generated customer IDs at C001."""
        with self.database.transaction() as connection:
            connection.execute("DELETE FROM stall_customers")
            connection.execute("DELETE FROM waiting")
            connection.execute("DELETE FROM missed")
            connection.execute(
                """
                UPDATE stalls
                SET customer_id = NULL, status = 'idle', last_called_at = NULL
                """
            )
            connection.execute(
                "INSERT OR REPLACE INTO settings (key, value) "
                "VALUES ('highlighted_stall', 'none')"
            )
            connection.execute(
                "INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)",
                ("next_customer_number", str(MIN_CUSTOMER_NUMBER)),
            )
        return self._publish()

    def set_display_title(self, title: str) -> QueueSnapshot:
        """Persist a non-empty display board title."""
        title = title.strip()
        if not title:
            raise QueueError("The display title cannot be empty.")
        with self.database.transaction() as connection:
            connection.execute(
                "INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)",
                ("display_title", title),
            )
        return self._publish()

    def set_sound_enabled(self, enabled: bool) -> QueueSnapshot:
        """Persist whether call announcements should play on the display."""
        with self.database.transaction() as connection:
            connection.execute(
                "INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)",
                ("sound_enabled", str(enabled).lower()),
            )
        return self._publish()

    def authenticate(self, username: str, password: str) -> bool:
        """Verify the configured local admin username and salted password hash."""
        with self.database.connection() as connection:
            rows = {
                row["key"]: row["value"]
                for row in connection.execute(
                    "SELECT key, value FROM settings WHERE key IN "
                    "('admin_salt', 'admin_password_hash')"
                )
            }
        if username != ADMIN_USERNAME:
            return False
        salt = rows.get("admin_salt")
        stored_hash = rows.get("admin_password_hash")
        if salt is None or stored_hash is None:
            return False
        candidate = self._password_hash(password, bytes.fromhex(salt))
        return secrets.compare_digest(candidate, stored_hash)

    def normalize_customer_id(self, customer_id: str) -> str:
        """Validate and uppercase a customer ID before it is shown or stored."""
        return self._validate_customer_id(customer_id)

    def _ensure_credentials(self) -> None:
        with self.database.transaction() as connection:
            if connection.execute(
                "SELECT 1 FROM settings WHERE key = 'admin_password_hash'"
            ).fetchone():
                return
            salt = secrets.token_bytes(16)
            connection.executemany(
                "INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)",
                (
                    ("admin_salt", salt.hex()),
                    (
                        "admin_password_hash",
                        self._password_hash(ADMIN_PASSWORD, salt),
                    ),
                ),
            )

    def _password_hash(self, password: str, salt: bytes) -> str:
        return hashlib.pbkdf2_hmac(
            "sha256", password.encode("utf-8"), salt, PASSWORD_HASH_ITERATIONS
        ).hex()

    def _assign_in_transaction(
        self,
        connection: Connection,
        stall_id: int,
        customer_id: str,
        replace: bool,
        from_waiting: bool = False,
        from_missed: bool = False,
        append: bool = False,
    ) -> None:
        current_customers = [
            row["customer_id"]
            for row in connection.execute(
                "SELECT customer_id FROM stall_customers WHERE stall_id = ? "
                "ORDER BY rowid",
                (stall_id,),
            )
        ]
        if current_customers and customer_id in current_customers:
            raise DuplicateCustomerError(
                f"{customer_id} is already being served at Stall {stall_id}; use Recall."
            )
        if current_customers and not replace and not append:
            raise OccupiedStallError(
                f"Stall {stall_id} is serving {', '.join(current_customers)}."
            )
        if from_waiting:
            connection.execute("DELETE FROM waiting WHERE customer_id = ?", (customer_id,))
        if from_missed:
            connection.execute("DELETE FROM missed WHERE customer_id = ?", (customer_id,))
        if current_customers and replace:
            connection.executemany(
                "INSERT INTO waiting (customer_id, added_at) VALUES (?, ?)",
                ((current_customer, self._now()) for current_customer in current_customers),
            )
            connection.execute(
                "DELETE FROM stall_customers WHERE stall_id = ?", (stall_id,)
            )
        now = self._now()
        connection.execute(
            """
            INSERT INTO stall_customers (stall_id, customer_id, assigned_at)
            VALUES (?, ?, ?)
            """,
            (stall_id, customer_id, now),
        )
        first_customer = (
            current_customers[0] if current_customers and not replace else customer_id
        )
        connection.execute(
            """
            UPDATE stalls
            SET customer_id = ?, status = 'serving', last_called_at = ?
            WHERE id = ?
            """,
            (first_customer, now, stall_id),
        )
        connection.execute(
            "INSERT OR REPLACE INTO settings (key, value) VALUES ('highlighted_stall', ?)",
            (str(stall_id),),
        )

    def _ensure_customer_available(
        self,         connection: Connection, customer_id: str, allowed_stall: int | None = None
    ) -> None:
        current = connection.execute(
            "SELECT stall_id FROM stall_customers WHERE customer_id = ?",
            (customer_id,),
        ).fetchone()
        if current is not None and current["stall_id"] != allowed_stall:
            raise DuplicateCustomerError(
                f"{customer_id} is already assigned to Stall {current['stall_id']}."
            )
        if connection.execute(
            "SELECT 1 FROM waiting WHERE customer_id = ?", (customer_id,)
        ).fetchone():
            raise DuplicateCustomerError(f"{customer_id} is already on the waiting list.")
        if connection.execute(
            "SELECT 1 FROM missed WHERE customer_id = ?", (customer_id,)
        ).fetchone():
            raise DuplicateCustomerError(f"{customer_id} is already in the missed list.")

    def _reset_customer_number_if_empty(self, connection: Connection) -> None:
        """Reset the next ID after the final active customer leaves the queue."""
        active_customer = connection.execute(
            """
            SELECT 1 FROM stall_customers
            UNION ALL SELECT 1 FROM waiting
            UNION ALL SELECT 1 FROM missed
            LIMIT 1
            """
        ).fetchone()
        if active_customer is None:
            connection.execute(
                "INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)",
                ("next_customer_number", str(MIN_CUSTOMER_NUMBER)),
            )

    def _validate_customer_id(self, customer_id: str) -> str:
        normalized = customer_id.strip().upper()
        if not re.fullmatch(CUSTOMER_ID_PATTERN, normalized):
            raise InvalidCustomerIdError("Enter a customer ID from C001 to C999.")
        number = int(normalized[1:])
        if not MIN_CUSTOMER_NUMBER <= number <= MAX_CUSTOMER_NUMBER:
            raise InvalidCustomerIdError("Enter a customer ID from C001 to C999.")
        return normalized

    def _validate_stall_id(self, stall_id: int) -> None:
        if type(stall_id) is not int or not FIRST_STALL <= stall_id <= LAST_STALL:
            raise QueueError(f"Select a stall from 1 to {STALL_COUNT}.")

    def _publish(self) -> QueueSnapshot:
        snapshot = self.get_snapshot()
        for callback in tuple(self._observers):
            callback(snapshot)
        return snapshot

    def _now(self) -> str:
        return datetime.now(timezone.utc).isoformat(timespec="microseconds")
