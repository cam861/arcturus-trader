"""Exercise R2 publication and exports without real credentials or cloud requests."""

import base64
import io
import json
import threading
from datetime import date
from uuid import uuid4

import jwt
import pytest
from botocore.exceptions import ClientError

from ops import vault
from trader import config, history, r2, storage

SETTINGS = {
    "bucket": "example-paper",
    "s3-api": f"https://{'a' * 32}.r2.cloudflarestorage.com/example-paper/",
    "access-key": "example",
    "secret-access-key": "x" * 64,
}


class Bucket:
    def __init__(self):
        self.objects = {}

    def put_object(self, *, Bucket, Key, Body, IfNoneMatch):
        assert IfNoneMatch == "*"
        if Key in self.objects:
            raise ClientError({"ResponseMetadata": {"HTTPStatusCode": 412}}, "PutObject")
        self.objects[Key] = Body

    def get_object(self, *, Bucket, Key):
        if Key not in self.objects:
            raise ClientError({"Error": {"Code": "NoSuchKey"}}, "GetObject")
        body = self.objects[Key]
        return {"ContentLength": len(body), "Body": io.BytesIO(body)}

    def get_paginator(self, method):
        assert method == "list_objects_v2"
        return self

    def paginate(self, *, Bucket, Prefix):
        for key, body in self.objects.items():
            if key.startswith(Prefix):
                yield {"Contents": [{"Key": key, "Size": len(body)}]}


@pytest.fixture
def registered(monkeypatch, tmp_path):
    bucket = Bucket()
    monkeypatch.setattr(config, "R2_ROLE", "writer")
    monkeypatch.setattr(config, "secret", lambda name: json.dumps(SETTINGS))
    monkeypatch.setattr(r2, "READER", tmp_path / "reader")
    monkeypatch.setattr(r2, "_client", lambda raw: bucket)
    store_id = str(uuid4())
    r2.R2Store(store_id, initialize=True)
    return store_id


def test_private_registration_and_conditional_writes(registered):
    store = storage.open_store(None, registered)
    with pytest.raises(storage.HistoryError):
        r2.R2Store(registered, initialize=True)
    with pytest.raises(storage.HistoryError):
        r2.R2Store(str(uuid4()))
    with pytest.raises(FileNotFoundError):
        store.read("missing", 32)
    with store.writer():
        with pytest.raises(storage.HistoryError):
            store.reserve(storage.ROUTINE_LIMIT)
        initial = store.reserve(500000)
        store.publish("data/a", b"123")
        store.publish("data/a", b"123")
        assert store.usage() == initial + 3
        for name in ["../data", "/outside", "data/a", storage.MARKER]:
            with pytest.raises(storage.HistoryError):
                store.publish(name, b"456")
        assert store.read("data/a", 3) == b"123"
        with pytest.raises(storage.HistoryError):
            store.read("data/a", 2)
    with pytest.raises(storage.HistoryError):
        store.publish("data/b", b"123")


def test_rebuild_and_read_only_export(registered, monkeypatch):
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
    args = (None, registered, "test", "SPY", day, day, "minute", False)
    result = history.download(*args)
    assert result["rows"] == 1
    assert history.download(*args)["reused"] == 1
    assert history.catalogue(None, registered)[0]["symbol"] == "SPY"
    assert storage.status(None, registered)["ready"]
    reader = json.loads(r2.READER.read_text())
    signed = base64.b64decode(reader["session"]).removeprefix(b"jwt/")
    claims = jwt.decode(
        signed,
        SETTINGS["secret-access-key"],
        algorithms=["HS256"],
        audience=r2._endpoint(SETTINGS).removeprefix("https://"),
    )
    assert claims["actions"] == ["GetObject", "HeadObject"]
    assert claims["paths"]["prefixPaths"] == [r2.PREFIX]
    assert claims["exp"] - claims["iat"] == 900
    assert SETTINGS["secret-access-key"] not in r2.READER.read_text()
    monkeypatch.setattr(config, "R2_ROLE", "reader")
    lines = list(history.export_csv(None, registered, result["manifest"]))
    assert len(lines) == 2
    with pytest.raises(storage.HistoryError), r2.R2Store(registered).writer():
        pytest.fail("reader received a writer lock")


def test_vault_fields_and_endpoint(monkeypatch):
    def read(title, field):
        assert title == "Cloudflare"
        return SETTINGS[field]

    monkeypatch.setattr(vault, "read_field", read)
    assert json.loads(vault.r2_settings(False)) == SETTINGS
    assert r2._endpoint(SETTINGS).endswith("cloudflarestorage.com")
    with pytest.raises(SystemExit):
        vault.r2_settings(True)
    for bad in ["https://example.org", SETTINGS["s3-api"] + "extra"]:
        with pytest.raises(storage.HistoryError):
            r2._endpoint({**SETTINGS, "s3-api": bad})


def test_parallel_range_reuses_verified_sessions_and_keeps_export_order(registered, monkeypatch):
    store = r2.R2Store(registered)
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
    args = (None, registered, "key", "SPY", first, last, "minute", False)
    result = history.download(*args)
    assert result["downloaded"] == 20
    monkeypatch.setattr(history, "_get", lambda *args: pytest.fail("unexpected fetch"))
    assert history.download(*args)["reused"] == 20
    rows = list(history.export_csv(None, registered, result["manifest"]))
    assert [row.split(",")[1] for row in rows[1:]] == history._sessions(first, last)
    bad_key = next(key for key in bucket.objects if key.endswith(".parquet"))
    bucket.objects[bad_key] = b"damaged"
    with pytest.raises(storage.HistoryError, match="checksum"):
        history.download(*args)


def test_parallel_writes_respect_one_reservation(registered):
    store = r2.R2Store(registered)
    with store.writer():
        store.reserve(65537)
        with pytest.raises(storage.HistoryError, match="reservation"):
            store.map_sessions(lambda key: store.publish(key, b"x"), ["data/a", "data/b"])
        assert len(list(store._objects("data/"))) == 1
        assert store.remaining == 0


def test_partial_listing_never_hides_existing_coverage(registered, monkeypatch):
    store = r2.R2Store(registered)
    keys = {f"manifests/massive/sessions/{n}.json": n for n in range(25)}

    def many_objects(prefix):
        for n in range(3000):
            yield {"Key": f"{r2.PREFIX}{prefix}other-{n}.json"}
        yield {"Key": r2.PREFIX + next(iter(keys))}

    monkeypatch.setattr(store, "_objects", many_objects)
    assert store.candidates(keys) == keys


def test_failed_parallel_batch_keeps_only_verified_coverage(registered, monkeypatch):
    bucket = r2.R2Store(registered).client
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
    args = (None, registered, "key", "SPY", first, last, "minute", False)
    with pytest.raises(storage.HistoryError, match="conflicts"):
        history.download(*args)
    assert not any("/ranges/" in key for key in bucket.objects)
    assert sum("/sessions/" in key for key in bucket.objects) == 1
    monkeypatch.setattr(bucket, "get_object", original)
    result = history.download(*args)
    assert result["reused"] == result["downloaded"] == 1
    assert requested[-1] == [first.isoformat()]
