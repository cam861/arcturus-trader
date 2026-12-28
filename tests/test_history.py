"""Exercise history against the same S3 contract as production."""

import threading
from datetime import date, datetime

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
from trader.storage import HistoryError, Store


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


def test_no_key_and_invalid_export_fail_locally(store):
    day = date(2024, 11, 29)
    with pytest.raises(HistoryError, match="API key"):
        download("", "SPY", day, day, "day", True)
    with pytest.raises(HistoryError, match="manifest ID"):
        export_csv("../", reader=store)
    assert not store.client.objects


class Provider:
    """Synthetic daily bars behind the provider call. Exercises the publication and locking."""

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


def fetch(start, end, symbol="TSLA", **kwargs):
    return download("key", symbol, start, end, "minute", True, **kwargs)


def test_long_range_downloads_in_parallel_without_holding_the_lock(store, monkeypatch):
    together = threading.Barrier(2, timeout=10)
    first = threading.Event()

    def during():
        # Another writer, such as the live recorder, must get the lock mid-download.
        with Store().writer():
            pass
        if not first.is_set():
            together.wait()
            first.set()

    provider = Provider(during=during)
    monkeypatch.setattr(history, "_get", provider)
    seen = []
    start, end = date(2021, 1, 1), date(2023, 12, 31)
    result = fetch(start, end, progress=lambda *args: seen.append(args))
    days = _sessions(start, end)
    assert result["rows"] == result["downloaded"] == len(days)
    assert (result["missing"], result["available_from"]) == ([], None)
    assert 2 <= provider.peak <= history.PARALLEL
    assert seen[-1] == (len(days), len(days)) and seen == sorted(seen)
    assert all(
        (date.fromisoformat(b) - date.fromisoformat(a)).days < 28 for a, b in provider.windows
    )
    provider.windows.clear()
    again = fetch(start, end)
    assert again["manifest"] == result["manifest"] and again["reused"] == len(days)
    assert provider.windows == []
    lines = list(export_csv(result["manifest"], reader=store))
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
        fetch(start, end)
    assert catalogue() == []
    monkeypatch.setattr(history, "_get", provider)
    result = fetch(start, end)
    assert result["reused"] > 100
    assert result["reused"] + result["downloaded"] == len(_sessions(start, end))


def test_dates_before_the_plan_or_listing_are_reported_not_failed(store, monkeypatch):
    provider = Provider(entitled=date(2022, 3, 10))
    monkeypatch.setattr(history, "_get", provider)
    result = fetch(date(2010, 1, 1), date(2022, 12, 31))
    assert result["available_from"] == "2022-03-10"
    assert (result["missing_count"], result["missing"]) == (0, [])
    # Older windows are not requested once the plan excludes one.
    assert len(provider.windows) < 11 + 3 * history.PARALLEL
    entry = catalogue()[0]
    assert (entry["start"], entry["end"], entry["gaps"]) == ("2022-03-10", "2022-12-30", [])
    with pytest.raises(HistoryError, match="No bars"):
        fetch(date(2010, 1, 1), date(2011, 1, 1), symbol="NEW")


def test_library_joins_requests_and_shows_undownloaded_gaps(store, monkeypatch):
    monkeypatch.setattr(history, "_get", Provider())
    newer = fetch(date(2023, 1, 1), date(2023, 6, 30))
    older = fetch(date(2021, 1, 1), date(2021, 6, 30))
    fetch(date(2023, 1, 1), date(2023, 1, 31), symbol="QQQ")
    entry = catalogue([newer["manifest"], older["manifest"]])[0]
    assert (entry["start"], entry["end"]) == ("2021-01-04", "2023-06-30")
    assert entry["gaps"] == [["2021-07-01", "2022-12-30"]] and entry["missing_count"] == 0
    middle = fetch(date(2021, 6, 1), date(2023, 1, 31))
    joined = catalogue([entry["manifest"], middle["manifest"]])[0]
    days = _sessions(date(2021, 1, 1), date(2023, 6, 30))
    assert joined["gaps"] == [] and joined["sessions"] == joined["rows"] == len(days)
    assert len(list(export_csv(joined["manifest"], reader=store))) == len(days) + 1
    # Rebuilding from the bucket alone reaches the same pinned library.
    store.client.objects[storage.PREFIX + "manifests/massive/ranges/" + "0" * 64 + ".json"] = (
        b"damaged"
    )
    rebuilt = {item["symbol"]: item for item in catalogue()}
    assert set(rebuilt) == {"TSLA", "QQQ"} and rebuilt["TSLA"] == joined


def test_session_without_trades_is_missing_not_a_gap(store, monkeypatch):
    provider = Provider()
    halted = "2023-02-15"
    monkeypatch.setattr(
        history,
        "_get",
        lambda c, s, t, a, days: provider(c, s, t, a, [d for d in days if d != halted]),
    )
    result = fetch(date(2023, 1, 1), date(2023, 3, 31))
    entry = catalogue()[0]
    assert result["missing"] == entry["missing"] == [halted]
    assert entry["gaps"] == []
