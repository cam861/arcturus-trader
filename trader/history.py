"""Completed US equity sessions from Massive, persisted in a registered shared store."""

import argparse
import csv
import hashlib
import io
import json
import re
import time
from collections.abc import Iterator
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from functools import cache
from pathlib import Path
from zoneinfo import ZoneInfo

import exchange_calendars
import httpx
import pyarrow as pa
import pyarrow.parquet as pq

from .storage import HistoryError, Store, register, status

__all__ = ["HistoryError", "download", "export_csv", "status", "validate_request"]

NY = ZoneInfo("America/New_York")
SCHEMA = "massive-us-stocks-v1"
DIGEST = re.compile(r"[0-9a-f]{64}")
MAX_PART = 500_000
MAX_MANIFEST = 500_000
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


@cache
def _calendar():
    return exchange_calendars.get_calendar("XNYS")


def _sessions(start: date, end: date) -> list[str]:
    calendar = _calendar()
    if start < calendar.first_session.date() or end > calendar.last_session.date():
        raise HistoryError("Date outside supported exchange calendar.")
    return [
        day.date().isoformat()
        for day in calendar.sessions_in_range(start.isoformat(), end.isoformat())
    ]


def validate_request(symbol: str, start: date, end: date, timespan: str, adjusted: bool) -> None:
    if not re.fullmatch(r"[A-Z][A-Z0-9]{0,9}(?:[.-][A-Z0-9]{1,5})?", symbol):
        raise HistoryError("Enter one uppercase US equity ticker.")
    if timespan not in ("minute", "day") or not isinstance(adjusted, bool):
        raise HistoryError("Choose day or minute bars and a split adjustment policy.")
    if not 0 <= (end - start).days < 366:
        raise HistoryError("Choose an ordered range of up to 366 calendar days.")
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
    url = f"https://api.massive.com/v2/aggs/ticker/{symbol}/range/1/{timespan}/{days[0]}/{days[-1]}"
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
                if code in (401, 403):
                    raise HistoryError(
                        "Massive denied access. Check API key, subscription and dates."
                    )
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
        and set(table["symbol"].to_pylist()) == {dataset["symbol"]}
        and set(table["session"].to_pylist()) == {day}
        and table.schema.metadata[b"dataset"] == _json(dataset)
        and all(
            _session_date(t, dataset["timespan"]) == day for t in table["event_time"].to_pylist()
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


def _publish(store: Store, dataset: dict, day: str, rows: list) -> dict:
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
    store.publish(_part(dataset["timespan"], day, entry["sha256"]), data)
    store.publish(_coverage(dataset, day), _json(entry))
    return entry


def _acquire(store: Store, dataset: dict, key: str, sessions: list[str]) -> tuple[dict, int]:
    parts = {}
    for day in sessions:
        try:
            raw = store.read(_coverage(dataset, day), MAX_MANIFEST)
        except FileNotFoundError:
            continue
        entry = json.loads(raw)
        if entry["date"] != day:
            raise HistoryError("Invalid session manifest.")
        _load(store, dataset, entry)
        parts[day] = entry
    reused = len(parts)
    store.reserve((len(sessions) - reused) * (MAX_PART + 150_000) + MAX_MANIFEST + 65536)
    if reused < len(sessions):
        if not key or not key.strip():
            raise HistoryError("Configure the Massive API key.")
        symbol, timespan, adjusted = dataset["symbol"], dataset["timespan"], dataset["adjusted"]
        with httpx.Client(
            headers={"Authorization": f"Bearer {key.strip()}"},
            timeout=30,
            follow_redirects=False,
        ) as client:
            for group in _groups(sessions, parts, timespan):
                store.verify()
                records = _get(client, symbol, timespan, adjusted, group)
                grouped = _bars(records, symbol, timespan, group)
                for day, rows in grouped.items():
                    if rows:
                        parts[day] = _publish(store, dataset, day, rows)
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
        store = Store(root, store_id)
        with store.writer():
            parts, reused = _acquire(store, dataset, key, sessions)
            if not parts:
                raise HistoryError("No historical bars returned. Check the ticker and coverage.")
            missing = [day for day in sessions if day not in parts]
            manifest = _json(
                {
                    **request,
                    "missing": missing,
                    "parts": [parts[day] for day in sessions if day in parts],
                }
            )
            digest = _hash(manifest)
            store.publish(f"manifests/massive/ranges/{digest}.json", manifest)
            return {
                "symbol": symbol,
                "timespan": timespan,
                "adjusted": adjusted,
                "start": start.isoformat(),
                "end": end.isoformat(),
                "rows": sum(part["rows"] for part in parts.values()),
                "reused": reused,
                "downloaded": len(parts) - reused,
                "missing": missing,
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
    if not DIGEST.fullmatch(manifest):
        raise HistoryError("Invalid manifest ID.")
    try:
        store = Store(root, store_id)
        raw = store.read(f"manifests/massive/ranges/{manifest}.json", MAX_MANIFEST)
        if _hash(raw) != manifest:
            raise HistoryError("Range manifest checksum mismatch.")
        pinned = json.loads(raw)
        dataset = pinned["dataset"]
        if dataset["schema"] != SCHEMA or not 1 <= len(pinned["parts"]) <= 366:
            raise HistoryError("Unsupported dataset revision.")
        tables = [_load(store, dataset, part) for part in pinned["parts"]]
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
    parser = argparse.ArgumentParser(description="Register a verified, empty shared directory.")
    parser.add_argument("action", choices=["init"])
    parser.add_argument("root", type=Path)
    parser.add_argument("--store-id", required=True)
    args = parser.parse_args()
    try:
        register(args.root, args.store_id)
    except HistoryError as error:
        parser.error(str(error))
    print("Shared data directory registered.")


if __name__ == "__main__":
    main()
