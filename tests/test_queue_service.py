"""Focused tests for queue state transitions and uniqueness."""

import sqlite3
from pathlib import Path

import pytest

from database import Database
from services.queue_service import (
    DuplicateCustomerError,
    MissingCustomerError,
    OccupiedStallError,
    QueueError,
    QueueService,
)


@pytest.fixture
def service(tmp_path: Path) -> QueueService:
    """Create an isolated service for one test."""
    return QueueService(Database(tmp_path / "queue-test.sqlite3"))


def test_assign_customer_sets_stall_and_display_highlight(service: QueueService) -> None:
    """Assign a normalized customer and expose its highlight."""
    snapshot = service.assign_customer(2, "c006")

    assert snapshot.stalls[1].customer_id == "C006"
    assert snapshot.stalls[1].status == "serving"
    assert snapshot.highlighted_stall == 2


def test_stalls_above_six_are_rejected(service: QueueService) -> None:
    """Keep the supported stall range limited to six."""
    with pytest.raises(QueueError, match="1 to 6"):
        service.assign_customer(7, "C007")


def test_legacy_stalls_above_six_are_moved_to_waiting(tmp_path: Path) -> None:
    """Preserve served customers when upgrading a database with twelve stalls."""
    database_path = tmp_path / "legacy-twelve-stalls.sqlite3"
    connection = sqlite3.connect(database_path)
    connection.execute(
        """
        CREATE TABLE stalls (
            id INTEGER PRIMARY KEY CHECK (id BETWEEN 1 AND 12),
            customer_id TEXT UNIQUE,
            status TEXT NOT NULL DEFAULT 'idle'
                CHECK (status IN ('idle', 'serving')),
            last_called_at TEXT
        )
        """
    )
    connection.execute(
        "INSERT INTO stalls VALUES (8, 'C070', 'serving', '2026-12-13T08:00:00+00:00')"
    )
    connection.commit()
    connection.close()

    snapshot = QueueService(Database(database_path)).get_snapshot()

    assert [stall.stall_id for stall in snapshot.stalls] == [1, 2, 3, 4, 5, 6]
    assert [record.customer_id for record in snapshot.waiting] == ["C070"]
    with Database(database_path).connection() as connection:
        schema = connection.execute(
            "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'stalls'"
        ).fetchone()["sql"]
    assert "BETWEEN 1 AND 6" in schema


def test_customer_cannot_be_added_to_a_second_queue_location(service: QueueService) -> None:
    """Reject IDs that already appear in any queue location."""
    service.add_waiting("C013")

    with pytest.raises(DuplicateCustomerError):
        service.assign_customer(2, "C013")

    snapshot = service.get_snapshot()
    assert [record.customer_id for record in snapshot.waiting] == ["C013"]
    assert snapshot.stalls[1].customer_id is None


def test_calling_multiple_waiting_customers_assigns_them_to_one_stall(
    service: QueueService,
) -> None:
    """Call a selected group to one stall while retaining their order."""
    for customer_id in ("C021", "C022", "C023"):
        service.add_waiting(customer_id)

    snapshot = service.call_waiting_group(2, ("C022", "C021"))

    assert snapshot.stalls[1].customer_id == "C022"
    assert snapshot.stalls[1].customer_ids == ("C022", "C021")
    assert [record.customer_id for record in snapshot.waiting] == ["C023"]

    snapshot = service.call_waiting_group(2, ("C023",))

    assert snapshot.stalls[1].customer_ids == ("C022", "C021", "C023")
    assert snapshot.waiting == ()


def test_group_call_is_atomic_when_a_customer_is_no_longer_waiting(
    service: QueueService,
) -> None:
    """Do not partially assign a selected group when one customer is missing."""
    service.add_waiting("C031")

    with pytest.raises(MissingCustomerError, match="C032 is no longer waiting"):
        service.call_waiting_group(2, ("C031", "C032"))

    snapshot = service.get_snapshot()
    assert [record.customer_id for record in snapshot.waiting] == ["C031"]
    assert snapshot.stalls[1].customer_ids == ()


def test_marking_a_group_missed_moves_every_customer(service: QueueService) -> None:
    """Move every customer assigned to a stall into Missed Numbers."""
    service.add_waiting("C041")
    service.add_waiting("C042")
    service.call_waiting_group(3, ("C041", "C042"))

    snapshot = service.mark_missed(3)

    assert snapshot.stalls[2].customer_ids == ()
    assert {record.customer_id for record in snapshot.missed} == {"C041", "C042"}


def test_clearing_a_group_removes_all_customers_from_the_stall(
    service: QueueService,
) -> None:
    """Clear every customer assigned together at one stall."""
    service.add_waiting("C051")
    service.add_waiting("C052")
    service.call_waiting_group(4, ("C051", "C052"))

    snapshot = service.clear_stall(4)

    assert snapshot.stalls[3].customer_id is None
    assert snapshot.stalls[3].customer_ids == ()
    assert snapshot.stalls[3].status == "idle"


def test_generated_customer_ids_increment_and_persist(service: QueueService) -> None:
    """Generate sequential IDs and keep the counter across service restarts."""
    first_id, _ = service.add_generated_customer()
    second_id, _ = service.add_generated_customer()

    restarted = QueueService(service.database)
    third_id, snapshot = restarted.add_generated_customer()

    assert (first_id, second_id, third_id) == ("C001", "C002", "C003")
    assert [record.customer_id for record in snapshot.waiting] == [
        "C001",
        "C002",
        "C003",
    ]


def test_generated_customer_ids_restart_after_last_customer_is_cleared(
    service: QueueService,
) -> None:
    """Restart allocation at C001 when clearing the final queue entry."""
    customer_id, _ = service.add_generated_customer()
    service.call_waiting(1, customer_id)

    service.clear_stall(1)

    with service.database.connection() as connection:
        next_number = connection.execute(
            "SELECT value FROM settings WHERE key = 'next_customer_number'"
        ).fetchone()["value"]
    next_id, _ = service.add_generated_customer()

    assert next_number == "1"
    assert next_id == "C001"


def test_generated_customer_id_does_not_restart_while_queue_has_waiting_customers(
    service: QueueService,
) -> None:
    """Keep the counter moving while any customer remains in the queue."""
    first_id, _ = service.add_generated_customer()
    service.call_waiting(1, first_id)
    service.add_generated_customer()
    service.clear_stall(1)

    next_id, _ = service.add_generated_customer()

    assert next_id == "C003"


def test_generated_customer_ids_restart_after_last_missed_customer_is_removed(
    service: QueueService,
) -> None:
    """Reset numbering when the final missed customer is removed."""
    customer_id, _ = service.add_generated_customer()
    service.call_waiting(1, customer_id)
    service.mark_missed(1)

    service.remove_missed(customer_id)

    next_id, _ = service.add_generated_customer()

    assert next_id == "C001"


def test_reset_queue_clears_all_locations_and_restarts_ids(service: QueueService) -> None:
    """Clear serving, waiting, and missed customers in one reset operation."""
    service.assign_customer(1, "C071")
    service.add_waiting("C072")
    service.assign_customer(2, "C073")
    service.mark_missed(2)
    with service.database.transaction() as connection:
        connection.execute(
            "UPDATE settings SET value = '80' WHERE key = 'next_customer_number'"
        )

    snapshot = service.reset_queue()
    next_id, _ = service.add_generated_customer()

    assert all(stall.customer_id is None for stall in snapshot.stalls)
    assert all(stall.customer_ids == () for stall in snapshot.stalls)
    assert all(stall.status == "idle" for stall in snapshot.stalls)
    assert snapshot.waiting == ()
    assert snapshot.missed == ()
    assert snapshot.highlighted_stall is None
    assert next_id == "C001"


def test_generated_customer_id_skips_ids_already_in_use(service: QueueService) -> None:
    """Avoid IDs assigned to customers already serving or marked missed."""
    service.add_waiting("C001")
    service.assign_customer(1, "C002")
    service.add_waiting("C003")
    service.call_waiting(1, "C003", replace=True)
    service.mark_missed(1)

    customer_id, _ = service.add_generated_customer()

    assert customer_id == "C004"


def test_mark_missed_moves_customer_and_clears_stall(service: QueueService) -> None:
    """Move a serving customer into the missed list."""
    service.assign_customer(2, "C006")

    snapshot = service.mark_missed(2)

    assert snapshot.stalls[1].customer_id is None
    assert [record.customer_id for record in snapshot.missed] == ["C006"]
    assert snapshot.highlighted_stall is None


def test_recall_missed_assigns_customer_to_selected_stall(service: QueueService) -> None:
    """Recall a missed customer to a different stall."""
    service.assign_customer(2, "C006")
    service.mark_missed(2)

    snapshot = service.recall_missed("C006", 4)

    assert snapshot.stalls[3].customer_id == "C006"
    assert snapshot.highlighted_stall == 4
    assert snapshot.missed == ()


def test_clear_stall_removes_current_customer(service: QueueService) -> None:
    """Clear a serving stall and its active highlight."""
    service.assign_customer(2, "C006")

    snapshot = service.clear_stall(2)

    assert snapshot.stalls[1].customer_id is None
    assert snapshot.stalls[1].status == "idle"
    assert snapshot.highlighted_stall is None


def test_clearing_an_older_stall_preserves_the_latest_call_highlight(
    service: QueueService,
) -> None:
    """Keep the current call highlighted when an older stall is cleared."""
    service.assign_customer(1, "C001")
    service.assign_customer(2, "C002")

    snapshot = service.clear_stall(1)

    assert snapshot.highlighted_stall == 2


def test_waiting_call_is_atomic_and_queues_replaced_customer(service: QueueService) -> None:
    """Move the waiting customer and retain a replaced customer in the queue."""
    service.assign_customer(2, "C006")
    service.add_waiting("C013")

    snapshot = service.call_waiting(2, "C013", replace=True)

    assert snapshot.stalls[1].customer_id == "C013"
    assert [record.customer_id for record in snapshot.waiting] == ["C006"]


def test_occupied_stall_rejection_rolls_back_waiting_call(service: QueueService) -> None:
    """Keep both queue locations unchanged when replacement is not confirmed."""
    service.assign_customer(2, "C006")
    service.add_waiting("C013")

    with pytest.raises(OccupiedStallError):
        service.call_waiting(2, "C013")

    snapshot = service.get_snapshot()
    assert snapshot.stalls[1].customer_id == "C006"
    assert [record.customer_id for record in snapshot.waiting] == ["C013"]


def test_legacy_display_title_updates_to_current_serving(tmp_path: Path) -> None:
    """Replace only the old default title when opening an existing database."""
    database_path = tmp_path / "legacy.sqlite3"
    database = Database(database_path)
    with database.transaction() as connection:
        connection.execute(
            "UPDATE settings SET value = 'Welcome to Service Desk' "
            "WHERE key = 'display_title'"
        )

    snapshot = QueueService(Database(database_path)).get_snapshot()

    assert snapshot.display_title == "Customer Service Center"

