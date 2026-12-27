"""Exercise the actual local storage contract without any market fixtures."""

import threading
from contextlib import contextmanager
from datetime import date, datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

import pytest

from trader import history, storage
from trader.history import (
    NY,
    _groups,
    _session_date,
    _sessions,
    catalogue,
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


def test_health_check_tolerates_staged_files_vanishing_mid_scan(store, monkeypatch):
    root, store_id = store
    stages = [root / f".partial-{index}" for index in range(20)]
    for stage in stages:
        stage.write_bytes(b"x")
    scandir = storage.os.scandir

    @contextmanager
    def racing(path):
        with scandir(path) as files:
            items = list(files)
        for stage in stages:
            stage.unlink(missing_ok=True)
        yield items

    monkeypatch.setattr(storage.os, "scandir", racing)
    assert status(root, store_id)["ready"]
    monkeypatch.undo()
    (root / MARKER).unlink()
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
        ("SPY", date(2003, 9, 9), day),
    ]:
        with pytest.raises(HistoryError):
            validate_request(*args, "day", True)
    validate_request("SPY", date(2003, 9, 10), day, "minute", True)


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


@pytest.fixture
def store():
    with TemporaryDirectory() as location:
        root, store_id = Path(location), str(uuid4())
        register(root, store_id)
        if status(root, store_id)["free_bytes"] < FREE_FLOOR + 5_000_000_000:
            pytest.skip("Filesystem has less free space than production safety floor")
        yield root, store_id


class Provider:
    """Synthetic daily bars behind the provider call. Exercises the real files and locks."""

    def __init__(self, listed=date.min, entitled=date.min, during=None):
        self.listed, self.entitled, self.during = listed, entitled, during
        self.windows, self.active, self.peak = [], 0, 0
        self.lock = threading.Lock()

    def __call__(self, client, symbol, timespan, adjusted, days):
        with self.lock:
            self.windows.append((days[0], days[-1]))
            self.active += 1
            self.peak = max(self.peak, self.active)
        try:
            if self.during:
                self.during()
            if date.fromisoformat(days[-1]) < self.entitled:
                raise history.NotEntitled("excluded")
            opening = max(self.listed, self.entitled)
            return [
                {
                    "t": int(history._calendar().session_open(day).timestamp() * 1000),
                    "o": 10,
                    "h": 12,
                    "l": 9,
                    "c": 11,
                    "v": 100,
                    "vw": 10,
                    "n": 3,
                }
                for day in days
                if date.fromisoformat(day) >= opening
            ]
        finally:
            with self.lock:
                self.active -= 1


def fetch(store, start, end, symbol="TSLA", **kwargs):
    return download(*store, "key", symbol, start, end, "minute", True, **kwargs)


def test_long_range_downloads_in_parallel_without_holding_the_drive(store, monkeypatch):
    root, store_id = store
    together = threading.Barrier(2, timeout=10)
    first = threading.Event()

    def during():
        # Another writer, such as the live recorder, must get the drive mid-download.
        with Store(root, store_id).writer():
            pass
        if not first.is_set():
            together.wait()
            first.set()

    provider = Provider(during=during)
    monkeypatch.setattr(history, "_get", provider)
    seen = []
    start, end = date(2021, 1, 1), date(2023, 12, 31)
    result = fetch(store, start, end, progress=lambda *args: seen.append(args))
    days = _sessions(start, end)
    assert result["rows"] == result["downloaded"] == len(days)
    assert (result["missing"], result["available_from"]) == ([], None)
    assert 2 <= provider.peak <= history.PARALLEL
    assert seen[-1] == (len(days), len(days)) and seen == sorted(seen)
    assert all(
        (date.fromisoformat(b) - date.fromisoformat(a)).days < 28 for a, b in provider.windows
    )
    provider.windows.clear()
    again = fetch(store, start, end)
    assert again["manifest"] == result["manifest"] and again["reused"] == len(days)
    assert provider.windows == []
    lines = list(export_csv(root, store_id, result["manifest"]))
    assert len(lines) == len(days) + 1
    assert [line.split(",")[1] for line in lines[1:]] == days


def test_failed_window_keeps_finished_sessions_for_the_retry(store, monkeypatch):
    monkeypatch.setattr(history, "PARALLEL", 1)
    provider = Provider()

    def broken(client, symbol, timespan, adjusted, days):
        if days[0] < "2022-06":
            raise HistoryError("Massive unreachable")
        return provider(client, symbol, timespan, adjusted, days)

    start, end = date(2022, 1, 1), date(2022, 12, 31)
    monkeypatch.setattr(history, "_get", broken)
    with pytest.raises(HistoryError, match="unreachable"):
        fetch(store, start, end)
    assert catalogue(*store) == []
    monkeypatch.setattr(history, "_get", provider)
    result = fetch(store, start, end)
    assert result["reused"] > 100
    assert result["reused"] + result["downloaded"] == len(_sessions(start, end))


def test_dates_before_the_plan_or_listing_are_reported_not_failed(store, monkeypatch):
    provider = Provider(entitled=date(2022, 3, 10))
    monkeypatch.setattr(history, "_get", provider)
    result = fetch(store, date(2010, 1, 1), date(2022, 12, 31))
    assert result["available_from"] == "2022-03-10"
    assert (result["missing_count"], result["missing"]) == (0, [])
    # Older windows are not requested once the plan excludes one.
    assert len(provider.windows) < 11 + 3 * history.PARALLEL
    entry = catalogue(*store)[0]
    assert (entry["start"], entry["end"], entry["gaps"]) == ("2022-03-10", "2022-12-30", [])
    with pytest.raises(HistoryError, match="No bars"):
        fetch(store, date(2010, 1, 1), date(2011, 1, 1), symbol="NEW")


def test_library_joins_requests_and_shows_undownloaded_gaps(store, monkeypatch):
    monkeypatch.setattr(history, "_get", Provider())
    root, store_id = store
    newer = fetch(store, date(2023, 1, 1), date(2023, 6, 30))
    older = fetch(store, date(2021, 1, 1), date(2021, 6, 30))
    fetch(store, date(2023, 1, 1), date(2023, 1, 31), symbol="QQQ")
    entry = catalogue(root, store_id, [newer["manifest"], older["manifest"]])[0]
    assert (entry["start"], entry["end"]) == ("2021-01-04", "2023-06-30")
    assert entry["gaps"] == [["2021-07-01", "2022-12-30"]] and entry["missing_count"] == 0
    middle = fetch(store, date(2021, 6, 1), date(2023, 1, 31))
    joined = catalogue(root, store_id, [entry["manifest"], middle["manifest"]])[0]
    days = _sessions(date(2021, 1, 1), date(2023, 6, 30))
    assert joined["gaps"] == [] and joined["sessions"] == joined["rows"] == len(days)
    assert len(list(export_csv(root, store_id, joined["manifest"]))) == len(days) + 1
    # Rebuilding from the drive alone reaches the same pinned library.
    (root / "manifests/massive/ranges" / ("0" * 64 + ".json")).write_text("damaged")
    rebuilt = {item["symbol"]: item for item in catalogue(root, store_id)}
    assert set(rebuilt) == {"TSLA", "QQQ"} and rebuilt["TSLA"] == joined


def test_session_without_trades_is_missing_not_a_gap(store, monkeypatch):
    provider = Provider()
    halted = "2023-02-15"
    monkeypatch.setattr(
        history,
        "_get",
        lambda c, s, t, a, days: provider(c, s, t, a, [d for d in days if d != halted]),
    )
    result = fetch(store, date(2023, 1, 1), date(2023, 3, 31))
    entry = catalogue(*store)[0]
    assert result["missing"] == entry["missing"] == [halted]
    assert entry["gaps"] == []
