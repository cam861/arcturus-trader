"""Exercise the actual local storage contract without any market fixtures."""

from datetime import date, datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

import pytest

from trader.history import (
    NY,
    _groups,
    _session_date,
    _sessions,
    download,
    export_csv,
    validate_request,
)
from trader.storage import (
    FREE_FLOOR,
    MARKER,
    ROUTINE_LIMIT,
    HistoryError,
    Store,
    _check_capacity,
    register,
    status,
)


def test_absent_volume_wrong_store_and_marker_removal():
    with TemporaryDirectory() as location:
        root = Path(location)
        store_id = str(uuid4())
        assert not status(root, store_id)["ready"]
        assert not (root / MARKER).exists()
        with pytest.raises(HistoryError):
            register(root / "missing", store_id)
        assert not (root / "missing").exists()
        register(root, store_id)
        assert not status(root, str(uuid4()))["ready"]
        store = Store(root, store_id)
        with pytest.raises(HistoryError):
            register(root, str(uuid4()))
        (root / MARKER).unlink()
        with pytest.raises(OSError):
            store.verify()


def test_capacity_thresholds():
    _check_capacity(ROUTINE_LIMIT - 2, FREE_FLOOR + 1, 1)
    with pytest.raises(HistoryError):
        _check_capacity(ROUTINE_LIMIT - 1, FREE_FLOOR + 1, 1)
    with pytest.raises(HistoryError):
        _check_capacity(0, FREE_FLOOR, 1)


def test_atomic_publication_preserves_existing_content():
    with TemporaryDirectory() as location:
        root = Path(location)
        store_id = str(uuid4())
        register(root, store_id)
        store = Store(root, store_id)
        with store.writer():
            if status(root, store_id)["free_bytes"] < FREE_FLOOR + 1_000_000:
                pytest.skip("Filesystem has less free space than production safety floor")
            store.reserve(1_000_000)
            value = uuid4().bytes
            store.publish("tmp/nonce", value)
            store.publish("tmp/nonce", value)
            with pytest.raises(HistoryError):
                store.publish("tmp/nonce", uuid4().bytes)
            assert store.read("tmp/nonce", 16) == value
            with pytest.raises(HistoryError):
                store.publish("../escape", value)
            (root / "alias").symlink_to(root / "tmp")
            with pytest.raises(HistoryError):
                store.publish("alias/escape", value)
            assert not status(root, store_id)["ready"]


def test_request_limits_and_exchange_holidays():
    day = date(2024, 11, 29)
    validate_request("BRK.B", day, day, "minute", False)
    assert _sessions(date(2024, 11, 27), day) == ["2024-11-27", "2024-11-29"]
    today = datetime.now(NY).date()
    for args in [
        ("../", day, day),
        ("SPY", today, today),
        ("SPY", day, date(2024, 11, 27)),
        ("SPY", date(2024, 11, 28), date(2024, 11, 28)),
        ("SPY", date(2023, 1, 1), day),
    ]:
        with pytest.raises(HistoryError):
            validate_request(*args, "day", True)


def test_vendor_daily_boundary_preserves_session_identity():
    first = datetime(2026, 12, 6, 21, tzinfo=NY)
    assert _session_date(first, "day") == date(2026, 12, 7)
    assert _session_date(first, "minute") == first.date()
    midnight = datetime(2024, 11, 29, tzinfo=NY)
    assert _session_date(midnight, "day") == midnight.date()


def test_covered_sessions_are_excluded_from_bounded_requests():
    sessions = _sessions(date(2024, 1, 1), date(2024, 12, 31))
    available = dict.fromkeys(sessions[::15])
    groups = list(_groups(sessions, available, "minute"))
    assert [day for group in groups for day in group] == [d for d in sessions if d not in available]
    for group in groups:
        assert (date.fromisoformat(group[-1]) - date.fromisoformat(group[0])).days < 28


def test_no_key_and_invalid_export_fail_locally():
    with TemporaryDirectory() as location:
        root = Path(location)
        store_id = str(uuid4())
        register(root, store_id)
        day = date(2024, 11, 29)
        with pytest.raises(HistoryError, match="API key|free space"):
            download(root, store_id, "", "SPY", day, day, "day", True)
        with pytest.raises(HistoryError, match="manifest ID"):
            export_csv(root, store_id, "../")
        assert list(root.iterdir()) == [root / MARKER]
