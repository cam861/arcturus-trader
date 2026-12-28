"""Completed US equity sessions from Massive, persisted in a registered shared store."""

import argparse
import csv
import hashlib
import io
import json
import re
import time
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from functools import cache
from pathlib import Path
from threading import Lock
from zoneinfo import ZoneInfo

import exchange_calendars
import httpx
import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.parquet as pq

from .storage import HistoryError, Store, open_store, register, status

__all__ = [
    "HistoryError",
    "catalogue",
    "download",
    "export_csv",
    "status",
    "tickers",
    "validate_request",
]

NY = ZoneInfo("America/New_York")
SCHEMA = "massive-us-stocks-v1"
API = "https://api.massive.com"
EARLIEST = date(2003, 9, 10)  # Massive's first published US equity session.
SYMBOL = re.compile(r"[A-Z][A-Z0-9]{0,9}(?:[.-][A-Z0-9]{1,5})?")
DIGEST = re.compile(r"[0-9a-f]{64}")
MAX_PART = 500_000
MAX_MANIFEST = 500_000
MAX_RANGE = 2_000_000
MAX_SESSIONS = 10_000
MAX_LISTED = 50  # Missing dates repeated in the journal. Manifests keep every one.
PARALLEL = 4
BATCH = 20  # Sessions published per lock, so the live recorder never waits for a whole range.
# Requests overlap, decoding does not. The broker loop shares this interpreter.
DECODING = Lock()
NUMBER = pa.decimal128(38, 14)
COLUMNS = pa.schema(
    [
        ("symbol", pa.string()),
        ("session", pa.date32()),
        ("event_time", pa.timestamp("ms", tz="UTC")),
        ("received_at", pa.timestamp("us", tz="UTC")),
        ("open", NUMBER),
        ("high", NUMBER),
        ("low", NUMBER),
        ("close", NUMBER),
        ("volume", NUMBER),
        ("vwap", NUMBER),
        ("trades", pa.int64()),
    ]
)


class NotEntitled(HistoryError):
    """The subscription excludes these dates."""


@cache
def _calendar():
    return exchange_calendars.get_calendar("XNYS", start=EARLIEST.isoformat())


def _sessions(start: date, end: date) -> list[str]:
    calendar = _calendar()
    if start < calendar.first_session.date() or end > calendar.last_session.date():
        raise HistoryError("Date outside supported exchange calendar.")
    return [
        day.date().isoformat()
        for day in calendar.sessions_in_range(start.isoformat(), end.isoformat())
    ]


def validate_request(symbol: str, start: date, end: date, timespan: str, adjusted: bool) -> None:
    if not SYMBOL.fullmatch(symbol):
        raise HistoryError("Enter one uppercase US equity ticker.")
    if timespan not in ("minute", "day") or not isinstance(adjusted, bool):
        raise HistoryError("Choose day or minute bars and a split adjustment policy.")
    if end < start:
        raise HistoryError("Choose an end date on or after the start date.")
    if start < EARLIEST:
        raise HistoryError("Massive history begins on 10 September 2003.")
    if end >= datetime.now(NY).date():
        raise HistoryError("Only dates before today in New York are available.")
    if not _sessions(start, end):
        raise HistoryError("No regular US equity sessions in this range.")


def _json(value: dict) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":")).encode()


def _hash(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _groups(sessions: list[str], available: dict, timespan: str) -> Iterator[list[str]]:
    """Skip covered sessions. Even including extended hours, stay below 50k base bars."""
    group = []
    for day in sessions:
        if group and (
            day in available
            or (
                timespan == "minute"
                and (date.fromisoformat(day) - date.fromisoformat(group[0])).days >= 28
            )
        ):
            yield group
            group = []
        if day not in available:
            group.append(day)
    if group:
        yield group


def _get(client: httpx.Client, symbol: str, timespan: str, adjusted: bool, days: list[str]) -> list:
    url = f"{API}/v2/aggs/ticker/{symbol}/range/1/{timespan}/{days[0]}/{days[-1]}"
    params = {"adjusted": str(adjusted).lower(), "sort": "asc", "limit": "50000"}
    for attempt in range(3):
        delay = 2**attempt
        try:
            with client.stream("GET", url, params=params) as response:
                code = response.status_code
                if code == 200:
                    payload = bytearray()
                    for block in response.iter_bytes(65536):
                        if len(payload) + len(block) > 16_000_000:
                            raise HistoryError("Massive response exceeded the safety limit.")
                        payload.extend(block)
                    with DECODING:
                        body = json.loads(payload, parse_float=Decimal)
                    if (
                        body.get("status") not in ("OK", "DELAYED")
                        or body.get("adjusted") is not adjusted
                        or body.get("ticker") != symbol
                        or body.get("next_url")
                        or not isinstance(body.get("results", []), list)
                        or body.get("resultsCount") != len(body.get("results", []))
                    ):
                        raise HistoryError("Unexpected or incomplete Massive response.")
                    return body.get("results", [])
                if code == 403:
                    raise NotEntitled(
                        "Your Massive subscription doesn't include this data. Try later dates."
                    )
                if code == 401:
                    raise HistoryError("Massive denied access. Check the API key.")
                if code != 429 and not 500 <= code < 600:
                    raise HistoryError(f"Massive request failed (HTTP {code}).")
                retry = response.headers.get("retry-after")
                if retry:
                    if not retry.isdecimal() or int(retry) > 30:
                        raise HistoryError("Massive requested a longer pause. Retry later.")
                    delay = max(delay, int(retry))
        except httpx.TransportError:
            pass
        if attempt < 2:
            time.sleep(delay)
    raise HistoryError("Massive unreachable, rate limited or temporarily unavailable. Retry later.")


def _session_date(instant: datetime, timespan: str) -> date:
    local = instant.astimezone(NY)
    # Massive's daily window moves to the previous evening with the first
    # overnight session on 2026-12-07. Preserve the original event timestamp.
    if timespan == "day" and local.date() >= date(2026, 12, 6) and local.hour == 21:
        return local.date() + timedelta(days=1)
    return local.date()


def _bars(results: list, symbol: str, timespan: str, days: list[str]) -> dict[str, list]:
    received = datetime.now(UTC)
    calendar = _calendar()
    by_day = {day: [] for day in days}
    bounds = {day: (calendar.session_open(day), calendar.session_close(day)) for day in days}
    previous = None
    for record in results:
        timestamp = record["t"]
        if type(timestamp) is not int:
            raise HistoryError("Invalid bar timestamp.")
        instant = datetime.fromtimestamp(timestamp / 1000, UTC)
        day = _session_date(instant, timespan).isoformat()
        if timespan == "minute" and not 9 <= instant.astimezone(NY).hour < 16:
            continue
        if day not in by_day or (previous and instant <= previous):
            raise HistoryError("Unexpected session, duplicate or unordered bar.")
        previous = instant
        rows = by_day[day]
        if timespan == "minute":
            if not bounds[day][0] <= instant < bounds[day][1]:
                continue
            if timestamp % 60000 != 0:
                raise HistoryError("Minute timestamps are misaligned.")
        elif rows:
            raise HistoryError("Multiple daily bars for one session.")
        o, h, low, c, volume = (Decimal(record[field]) for field in "ohlcv")
        if not (0 < low <= min(o, c) <= max(o, c) <= h and volume >= 0):
            raise HistoryError("Invalid OHLCV bar.")
        rows.append(
            {
                "symbol": symbol,
                "session": date.fromisoformat(day),
                "event_time": instant,
                "received_at": received,
                "open": o,
                "high": h,
                "low": low,
                "close": c,
                "volume": volume,
                "vwap": record.get("vw"),
                "trades": record.get("n"),
            }
        )
    return by_day


def _coverage(dataset: dict, day: str) -> str:
    return f"manifests/massive/sessions/{_hash(_json({**dataset, 'date': day}))}.json"


def _part(timespan: str, day: str, checksum: str) -> str:
    return f"market-data/massive/stocks-{timespan}/date={day}/{checksum}.parquet"


def _table(data: bytes, dataset: dict, entry: dict) -> pa.Table:
    if len(data) != entry["bytes"] or _hash(data) != entry["sha256"]:
        raise HistoryError("Stored partition checksum mismatch.")
    table = pq.ParquetFile(pa.BufferReader(data)).read()
    day = date.fromisoformat(entry["date"])
    if not (
        table.num_rows == entry["rows"] > 0
        and table.schema.equals(COLUMNS)
        and pc.unique(table["symbol"]).to_pylist() == [dataset["symbol"]]
        and pc.unique(table["session"]).to_pylist() == [day]
        and table.schema.metadata[b"dataset"] == _json(dataset)
        # A session is one interval, so its first and last events bound the rest.
        and all(
            _session_date(t, dataset["timespan"]) == day
            for t in pc.min_max(table["event_time"]).as_py().values()
        )
    ):
        raise HistoryError("Partition schema, symbol, session or row count mismatch.")
    return table


def _load(store: Store, dataset: dict, entry: dict) -> pa.Table:
    if not DIGEST.fullmatch(entry["sha256"]):
        raise HistoryError("Invalid partition digest.")
    day = date.fromisoformat(entry["date"]).isoformat()
    data = store.read(_part(dataset["timespan"], day, entry["sha256"]), MAX_PART)
    return _table(data, dataset, entry)


def _encode(dataset: dict, day: str, rows: list) -> tuple[dict, bytes]:
    output = io.BytesIO()
    table = pa.Table.from_pylist(rows, schema=COLUMNS).replace_schema_metadata(
        {b"dataset": _json(dataset)}
    )
    pq.write_table(table, output, compression="zstd")
    data = output.getvalue()
    if len(data) > MAX_PART:
        raise HistoryError("Oversized session partition.")
    entry = {"date": day, "sha256": _hash(data), "bytes": len(data), "rows": len(rows)}
    _table(data, dataset, entry)
    return entry, data


def _fetch(
    client: httpx.Client, dataset: dict, group: list[str]
) -> list[tuple[dict, bytes]] | None:
    """One provider window, reduced to compressed sessions. None marks an excluded period."""
    symbol, timespan = dataset["symbol"], dataset["timespan"]
    try:
        records = _get(client, symbol, timespan, dataset["adjusted"], group)
    except NotEntitled:
        return None
    with DECODING:
        grouped = _bars(records, symbol, timespan, group)
        return [_encode(dataset, day, rows) for day, rows in grouped.items() if rows]


def _windows(client, dataset: dict, groups: list[list[str]]) -> Iterator[tuple[list[str], list]]:
    """Fetch in parallel, newest first. Stop asking once the subscription refuses older dates."""
    pending = list(reversed(groups))
    excluded = False
    with ThreadPoolExecutor(PARALLEL, thread_name_prefix="massive") as pool:
        running = []
        try:
            while pending or running:
                while pending and not excluded and len(running) < PARALLEL * 2:
                    group = pending.pop(0)
                    running.append((group, pool.submit(_fetch, client, dataset, group)))
                if not running:
                    return
                group, future = running.pop(0)
                encoded = future.result()
                if encoded is None:
                    excluded = True
                yield group, encoded or []
        finally:
            for _, future in running:
                future.cancel()


def _held(store: Store, dataset: dict, sessions: list[str]) -> dict:
    """Check only possible hits, verifying both metadata and data before reuse."""
    keys = {_coverage(dataset, day): day for day in sessions}

    def verify(key):
        try:
            raw = store.read(key, MAX_MANIFEST)
        except FileNotFoundError:
            return None
        entry = json.loads(raw)
        if entry["date"] != keys[key]:
            raise HistoryError("Invalid session manifest.")
        _load(store, dataset, entry)
        return entry

    entries = store.map_sessions(verify, store.candidates(keys))
    return {entry["date"]: entry for entry in entries if entry is not None}


def _acquire(
    store: Store, dataset: dict, key: str, sessions: list[str], progress: Callable[[int, int], None]
) -> tuple[dict, int]:
    def publish(item):
        entry, data = item
        day = entry["date"]
        # Publish coverage only after the corresponding Parquet data verifies.
        store.publish(_part(dataset["timespan"], day, entry["sha256"]), data)
        store.publish(_coverage(dataset, day), _json(entry))

    parts = _held(store, dataset, sessions)
    reused = done = len(parts)
    progress(done, len(sessions))
    if reused == len(sessions):
        return parts, reused
    with store.writer():
        # Refuse the whole range now if it can't fit. Batches below reserve their actual size.
        used = store.reserve((len(sessions) - reused) * (MAX_PART + 150_000) + MAX_RANGE + 65536)
    if not key or not key.strip():
        raise HistoryError("Configure the Massive API key.")
    with httpx.Client(
        headers={"Authorization": f"Bearer {key.strip()}"},
        timeout=30,
        follow_redirects=False,
    ) as client:
        groups = list(_groups(sessions, parts, dataset["timespan"]))
        for group, encoded in _windows(client, dataset, groups):
            for index in range(0, len(encoded), BATCH):
                batch = encoded[index : index + BATCH]
                size = sum(len(data) + 150_000 for _, data in batch)
                with store.writer():
                    store.reserve(size, used)
                    store.map_sessions(publish, batch)
                    parts.update((entry["date"], entry) for entry, _ in batch)
                used += size
                progress(done + index + len(batch), len(sessions))
            done += len(group)
            progress(done, len(sessions))
    if not parts:
        raise HistoryError(
            "No bars returned. Check the ticker, its listing dates and your Massive plan."
        )
    return parts, reused


def download(
    root: Path,
    store_id: str,
    key: str,
    symbol: str,
    start: date,
    end: date,
    timespan: str,
    adjusted: bool,
    progress: Callable[[int, int], None] = lambda done, total: None,
) -> dict:
    validate_request(symbol, start, end, timespan, adjusted)
    sessions = _sessions(start, end)
    dataset = {
        "provider": "massive",
        "schema": SCHEMA,
        "symbol": symbol,
        "timespan": timespan,
        "adjusted": adjusted,
        "calendar": "XNYS",
        "volume_unit": "shares",
        "session_filter": "regular" if timespan == "minute" else "vendor-day",
    }
    request = {"dataset": dataset, "start": start.isoformat(), "end": end.isoformat()}
    try:
        store = open_store(root, store_id)
        parts, reused = _acquire(store, dataset, key, sessions, progress)
        manifest = _json(
            {
                **request,
                "missing": [day for day in sessions if day not in parts],
                "parts": [parts[day] for day in sessions if day in parts],
            }
        )
        digest = _pin(store, manifest)
        first = min(parts)
        # Dates before the first bar predate the listing or the subscription. Report them once.
        missing = [day for day in sessions if day > first and day not in parts]
        return {
            "symbol": symbol,
            "timespan": timespan,
            "adjusted": adjusted,
            "start": start.isoformat(),
            "end": end.isoformat(),
            "available_from": first if first != sessions[0] else None,
            "rows": sum(part["rows"] for part in parts.values()),
            "reused": reused,
            "downloaded": len(parts) - reused,
            "missing": missing[:MAX_LISTED],
            "missing_count": len(missing),
            "manifest": digest,
            "fingerprint": _hash(_json(request)),
        }
    except HistoryError:
        raise
    except OSError:
        raise HistoryError("Shared storage error. Check volume, access and capacity.") from None
    except (
        ValueError,
        TypeError,
        KeyError,
        AttributeError,
        ArithmeticError,
        httpx.HTTPError,
        pa.ArrowException,
    ):
        # Neither provider payloads, raw HTTP errors nor host paths belong in the journal.
        raise HistoryError("Unable to validate Massive data or stored partitions.") from None


def _pin(store: Store, manifest: bytes) -> str:
    if len(manifest) > MAX_RANGE:
        raise HistoryError("Range manifest exceeds the supported size.")
    digest = _hash(manifest)
    path = f"manifests/massive/ranges/{digest}.json"
    try:
        if store.read(path, MAX_RANGE) == manifest:
            return digest
    except FileNotFoundError:
        pass
    with store.writer():
        store.reserve(len(manifest) + 65536)
        store.publish(path, manifest)
    return digest


def _pinned(store: Store, manifest: str) -> dict:
    if not DIGEST.fullmatch(manifest):
        raise HistoryError("Invalid manifest ID.")
    raw = store.read(f"manifests/massive/ranges/{manifest}.json", MAX_RANGE)
    if _hash(raw) != manifest:
        raise HistoryError("Range manifest checksum mismatch.")
    pinned = json.loads(raw)
    if pinned["dataset"]["schema"] != SCHEMA or not 1 <= len(pinned["parts"]) <= MAX_SESSIONS:
        raise HistoryError("Unsupported dataset revision.")
    return pinned


def _runs(sessions: list[str], selected: set[str]) -> list[list[str]]:
    """Collapse selected sessions into inclusive [first, last] pairs."""
    runs, previous = [], False
    for day in sessions:
        if day in selected:
            if previous:
                runs[-1][1] = day
            else:
                runs.append([day, day])
        previous = day in selected
    return runs


def _merge(store: Store, dataset: dict, ranges: list[dict]) -> dict:
    parts, requested = {}, set()
    for pinned in ranges:
        parts.update({part["date"]: part for part in pinned["parts"]})
        days = _sessions(date.fromisoformat(pinned["start"]), date.fromisoformat(pinned["end"]))
        requested.update(
            day for day in days if not any(a <= day <= b for a, b in pinned.get("gaps", []))
        )
    days = _sessions(date.fromisoformat(min(parts)), date.fromisoformat(max(parts)))
    absent = [day for day in days if day not in parts]
    missing = [day for day in absent if day in requested]
    gaps = _runs(days, {day for day in absent if day not in requested})
    digest = _pin(
        store,
        _json(
            {
                "dataset": dataset,
                "start": days[0],
                "end": days[-1],
                "missing": missing,
                "gaps": gaps,
                "parts": [parts[day] for day in days if day in parts],
            }
        ),
    )
    return {
        "symbol": dataset["symbol"],
        "timespan": dataset["timespan"],
        "adjusted": dataset["adjusted"],
        "start": days[0],
        "end": days[-1],
        "sessions": len(parts),
        "rows": sum(part["rows"] for part in parts.values()),
        "bytes": sum(part["bytes"] for part in parts.values()),
        "missing": missing[:MAX_LISTED],
        "missing_count": len(missing),
        "gaps": gaps,
        "manifest": digest,
    }


def catalogue(root: Path, store_id: str, manifests: list[str] | None = None) -> list[dict]:
    """Merge pinned ranges into one continuous, exportable entry per ticker and bar type.

    Without manifests, rebuild from every range in the configured store.
    """
    try:
        store = open_store(root, store_id)
        rebuild = manifests is None
        if rebuild:
            manifests = store.ranges()
        ranges = {}
        for manifest in manifests:
            try:
                pinned = _pinned(store, manifest)
            except (HistoryError, ValueError, KeyError, TypeError):
                if not rebuild:
                    raise
                continue  # One damaged range must not hide the rest of the library.
            ranges.setdefault(_json(pinned["dataset"]), []).append(pinned)
        return [_merge(store, items[0]["dataset"], items) for items in ranges.values()]
    except HistoryError:
        raise
    except (OSError, ValueError, KeyError, TypeError):
        raise HistoryError("Cannot read the market data library. Check the volume.") from None


def tickers(key: str) -> dict[str, tuple[str, str]]:
    """Active US stocks and funds as symbol to name and type. The key goes only to Massive."""
    if not key or not key.strip():
        raise HistoryError("Configure the Massive API key.")
    url = f"{API}/v3/reference/tickers?market=stocks&active=true&limit=1000&sort=ticker&order=asc"
    found = {}
    try:
        with httpx.Client(
            headers={"Authorization": f"Bearer {key.strip()}"}, timeout=30, follow_redirects=False
        ) as client:
            for _ in range(50):
                response = client.get(url)
                if response.status_code != 200:
                    raise HistoryError(f"Ticker list failed (HTTP {response.status_code}).")
                body = response.json()
                for item in body["results"]:
                    if SYMBOL.fullmatch(item["ticker"]):
                        found[item["ticker"]] = (
                            str(item.get("name") or "")[:200],
                            str(item.get("type") or "")[:20],
                        )
                url = body.get("next_url")
                if not url:
                    return found
                if not url.startswith(API + "/"):
                    break
    except (httpx.HTTPError, ValueError, KeyError, TypeError, AttributeError):
        raise HistoryError("Ticker list unavailable. Retrying later.") from None
    raise HistoryError("Unexpected ticker list response.")


def _csv_lines(tables: list[pa.Table]) -> Iterator[str]:
    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(COLUMNS.names)
    yield output.getvalue()
    for table in tables:
        output.seek(0)
        output.truncate()
        writer.writerows(row.values() for row in table.to_pylist())
        yield output.getvalue()


def export_csv(root: Path, store_id: str, manifest: str) -> Iterator[str]:
    return _csv_lines(verified_tables(root, store_id, manifest)[1])


def verified_tables(root: Path, store_id: str, manifest: str) -> tuple[dict, list[pa.Table]]:
    """Verify every referenced partition before sending the HTTP response."""
    try:
        store = open_store(root, store_id)
        pinned = _pinned(store, manifest)
        tables = store.map_sessions(
            lambda part: _load(store, pinned["dataset"], part), pinned["parts"]
        )
        return pinned, tables
    except HistoryError:
        raise
    except (
        ValueError,
        TypeError,
        KeyError,
        AttributeError,
        ArithmeticError,
        httpx.HTTPError,
        pa.ArrowException,
        OSError,
    ):
        raise HistoryError(
            "Cannot read verified dataset. Check registered volume and files."
        ) from None


def main():
    parser = argparse.ArgumentParser(description="Register an empty data store.")
    parser.add_argument("action", choices=["init", "init-r2"])
    parser.add_argument("root", nargs="?", type=Path)
    parser.add_argument("--store-id", required=True)
    args = parser.parse_args()
    try:
        from . import config

        if args.action == "init-r2":
            from .r2 import R2Store

            if args.root or config.R2_ROLE != "writer" or config.STORE_ID != args.store_id:
                parser.error("Use the R2 worker with its configured store UUID.")
            R2Store(args.store_id, initialize=True)
            print("Paper R2 store registered.")
            return
        if not args.root or config.R2_ROLE:
            parser.error("Specify a directory for local storage without the R2 overlay.")
        register(args.root, args.store_id)
    except HistoryError as error:
        parser.error(str(error))
    print("Shared data directory registered.")


if __name__ == "__main__":
    main()
