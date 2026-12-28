"""S3 publication, reuse, reader permissions and recovery."""

import io
import json
import threading
from datetime import date

import pytest
from fastapi.testclient import TestClient

from ops import vault
from trader import history, reader, storage


def test_conditional_writes(store):
    with pytest.raises(FileNotFoundError):
        store.read("missing", 32)
    with store.writer():
        with pytest.raises(storage.HistoryError):
            store.reserve(storage.ROUTINE_LIMIT)
        initial = store.reserve(500000)
        store.publish("data/a", b"123")
        store.publish("data/a", b"123")
        assert store.usage() == initial + 3
        for name in ["../data", "/outside", "data/a"]:
            with pytest.raises(storage.HistoryError):
                store.publish(name, b"456")
        assert store.read("data/a", 3) == b"123"
        with pytest.raises(storage.HistoryError):
            store.read("data/a", 2)
    with pytest.raises(storage.HistoryError):
        store.publish("data/b", b"123")


def test_rebuild_and_read_only_export(store, monkeypatch):
    day = date(2024, 11, 29)
    opening = history._calendar().session_open(day.isoformat())
    bar = {
        "t": int(opening.timestamp() * 1000),
        "o": 10,
        "h": 12,
        "l": 9,
        "c": 11,
        "v": 100,
        "vw": 10,
        "n": 3,
    }
    monkeypatch.setattr(history, "_get", lambda *args: [bar])
    args = ("test", "SPY", day, day, "minute", False)
    result = history.download(*args)
    assert result["rows"] == 1
    assert history.download(*args)["reused"] == 1
    assert history.catalogue()[0]["symbol"] == "SPY"
    assert storage.status()["ready"]
    with TestClient(reader.app) as client:
        monkeypatch.setattr(reader, "_client", lambda: client)
        lines = list(history.export_csv(result["manifest"], reader=reader.WebReader()))
        assert len(lines) == 2
        assert client.get("/objects/other/key").status_code == 404
        assert client.put("/objects/other/key").status_code == 405


@pytest.mark.parametrize(
    "labels",
    [
        ("bucket", "endpoint", "access_key", "secret"),
        ("bucket", "s3-api", "access-key", "secret-access-key"),
    ],
)
def test_s3_config(monkeypatch, labels):
    monkeypatch.delenv("S3_ENDPOINT", raising=False)
    values = ["paper", "https://objects.example.org/paper/", "example", "testing"]
    fields = [{"label": k, "value": v} for k, v in zip(labels, values, strict=True)]
    monkeypatch.setattr(vault, "op", lambda *args: {"fields": fields})
    settings = json.loads(vault.s3_settings())
    assert storage._endpoint(settings) == "https://objects.example.org"
    assert settings["secret"] == "testing" and settings["access_key"] == "example"
    for bad in ["http://remote.example.org", "https://user:pass@example.org"]:
        with pytest.raises(storage.HistoryError):
            storage._endpoint({**settings, "endpoint": bad})


def test_storage_health_fails_closed(store, monkeypatch):
    def fail(**kwargs):
        raise OSError("private details")

    monkeypatch.setattr(store.client, "head_bucket", fail)
    result = storage.status()
    assert not result["ready"]
    assert "private" not in result["message"]


def test_parallel_range_reuses_verified_sessions_and_keeps_export_order(store, monkeypatch):
    bucket = store.client
    reads = []
    original = bucket.get_object
    overlap = threading.Barrier(2, timeout=5)
    verified = set()
    first_keys = iter([True, True])
    put = bucket.put_object

    def get_object(**kwargs):
        key = kwargs["Key"]
        reads.append(key)
        data = original(**kwargs)
        if key.endswith(".parquet"):
            verified.add(key.split("/")[-1].removesuffix(".parquet"))
        return data

    def put_object(**kwargs):
        key = kwargs["Key"]
        if key.endswith(".parquet") and next(first_keys, False):
            overlap.wait()
        if "/sessions/" in key:
            assert json.loads(kwargs["Body"])["sha256"] in verified
        put(**kwargs)

    def bars(client, symbol, timespan, adjusted, days):
        assert not any("/sessions/" in key for key in reads)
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
        ]

    monkeypatch.setattr(bucket, "get_object", get_object)
    monkeypatch.setattr(bucket, "put_object", put_object)
    monkeypatch.setattr(history, "_get", bars)
    first, last = date(2024, 4, 1), date(2024, 4, 26)
    args = ("key", "SPY", first, last, "minute", False)
    result = history.download(*args)
    assert result["downloaded"] == 20
    monkeypatch.setattr(history, "_get", lambda *args: pytest.fail("unexpected fetch"))
    assert history.download(*args)["reused"] == 20
    rows = list(history.export_csv(result["manifest"], reader=store))
    assert [row.split(",")[1] for row in rows[1:]] == history._sessions(first, last)
    bad_key = next(key for key in bucket.objects if key.endswith(".parquet"))
    bucket.objects[bad_key] = b"damaged"
    with pytest.raises(storage.HistoryError, match="checksum"):
        history.download(*args)


def test_parallel_writes_respect_one_reservation(store):
    with store.writer():
        store.reserve(65537)
        with pytest.raises(storage.HistoryError, match="reservation"):
            store.map_sessions(lambda key: store.publish(key, b"x"), ["data/a", "data/b"])
        assert len(list(store._objects("data/"))) == 1
        assert store.remaining == 0


def test_partial_listing_never_hides_existing_coverage(store, monkeypatch):
    keys = {f"manifests/massive/sessions/{n}.json": n for n in range(25)}

    def many_objects(prefix):
        for n in range(3000):
            yield {"Key": f"{storage.PREFIX}{prefix}other-{n}.json"}
        yield {"Key": storage.PREFIX + next(iter(keys))}

    monkeypatch.setattr(store, "_objects", many_objects)
    assert store.candidates(keys) == keys


def test_failed_parallel_batch_keeps_only_verified_coverage(store, monkeypatch):
    bucket = store.client
    first, last = date(2024, 4, 1), date(2024, 4, 2)
    requested = []

    def bars(client, symbol, timespan, adjusted, days):
        requested.append(days)
        return [
            {
                "t": int(history._calendar().session_open(day).timestamp() * 1000),
                "o": 25,
                "h": 27,
                "l": 24,
                "c": 26,
                "v": 100,
                "n": 10,
            }
            for day in days
        ]

    original = bucket.get_object
    completed = threading.Event()

    def damaged(**kwargs):
        if "/sessions/" in kwargs["Key"] and kwargs["Key"] in bucket.objects:
            completed.set()
        if "/date=2024-04-01/" in kwargs["Key"]:
            # Make this a partial success even when the first task starts immediately.
            assert completed.wait(5)
            return {"ContentLength": 1, "Body": io.BytesIO(b"x")}
        return original(**kwargs)

    monkeypatch.setattr(history, "_get", bars)
    monkeypatch.setattr(bucket, "get_object", damaged)
    args = ("key", "SPY", first, last, "minute", False)
    with pytest.raises(storage.HistoryError, match="conflicts"):
        history.download(*args)
    assert not any("/ranges/" in key for key in bucket.objects)
    assert sum("/sessions/" in key for key in bucket.objects) == 1
    monkeypatch.setattr(bucket, "get_object", original)
    result = history.download(*args)
    assert result["reused"] == result["downloaded"] == 1
    assert requested[-1] == [first.isoformat()]
