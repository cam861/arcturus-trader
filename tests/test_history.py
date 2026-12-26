"""Exercise the actual local storage contract without any market fixtures."""

from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

import pytest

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
