"""Run with 'docker compose exec -T worker python - < ops/check_storage.py'."""

from datetime import date
from unittest.mock import patch
from uuid import uuid4

from trader import history, storage


def bars(client, symbol, timespan, adjusted, days):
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


def check():
    # Never run against the library prefix. Only this process uses the random namespace.
    prefix = storage.PREFIX + "_checks/" + uuid4().hex + "/"
    with patch.object(storage, "PREFIX", prefix):
        store = storage.Store()
        store.verify()
        if next(store._objects(), None) is not None:
            raise RuntimeError("Test prefix already exists")
        try:
            with store.writer():
                store.reserve(500000)
                store.publish("probe", b"one")
                store.publish("probe", b"one")
                try:
                    store.publish("probe", b"two")
                except storage.HistoryError:
                    pass
                else:
                    raise AssertionError("Conditional creation is unsupported")
                assert store.read("probe", 3) == b"one"
                assert store.stamp("probe")[-1] == 3
            assert storage.status()["ready"]
            args = ("test", "TEST", date(2024, 4, 1), date(2024, 4, 2), "minute", False)
            with patch.object(history, "_get", bars):
                result = history.download(*args)
            assert result["downloaded"] == 2
            with patch.object(history, "_get", side_effect=AssertionError("unexpected request")):
                assert history.download(*args)["reused"] == 2
            (entry,) = history.catalogue()
            assert entry["rows"] == 2
            lines = list(history.export_csv(entry["manifest"], reader=store))
            assert [line.split(",")[1] for line in lines[1:]] == ["2024-04-01", "2024-04-02"]
        finally:
            for obj in list(store._objects()):
                if obj["Key"].startswith(prefix):
                    store.client.delete_object(Bucket=store.bucket, Key=obj["Key"])
            assert not list(store._objects())
    print("Passed S3 health, conditional writes, verification, download, reuse, index and export.")


if __name__ == "__main__":
    check()
