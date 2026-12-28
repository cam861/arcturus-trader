"""Single-writer shared drive. Only explicit registration may create a marker."""

import fcntl
import os
import shutil
import stat
import tempfile
from contextlib import contextmanager
from pathlib import Path
from uuid import UUID

from . import config

MARKER = ".arcturus-store"
GB = 1_000_000_000
LIMIT = 500 * GB
ROUTINE_LIMIT = 450 * GB
FREE_FLOOR = 20 * GB


class HistoryError(Exception):
    """A message safe to display to the operator."""


def _identity(store_id: str) -> bytes:
    try:
        return f"arcturus-v1 {UUID(store_id)}\n".encode("ascii")
    except (ValueError, AttributeError, TypeError):
        raise HistoryError("Configure a valid shared store UUID.") from None


def _directory(path: Path) -> None:
    if not stat.S_ISDIR(path.lstat().st_mode):
        raise HistoryError("Shared store path must be a directory without symlinks.")


def register(root: Path, store_id: str) -> None:
    """Refuse to adopt existing files or create a missing mount point."""
    marker = _identity(store_id)
    try:
        _directory(root)
        if any(root.iterdir()):
            raise HistoryError("Register an empty directory on the verified volume.")
        with (root / MARKER).open("xb") as handle:
            handle.write(marker)
            handle.flush()
            os.fsync(handle.fileno())
    except OSError:
        raise HistoryError("Cannot register store. Check mount and write access.") from None


def _check_capacity(used: int, free: int, reservation: int) -> None:
    if used + reservation >= ROUTINE_LIMIT:
        raise HistoryError("Shared data would reach the 450 GB routine limit.")
    if free - reservation < FREE_FLOOR:
        raise HistoryError("Keep at least 20 GB of physical free space.")


def _usage(directory: Path) -> int:
    total = 0
    with os.scandir(directory) as files:
        for item in files:
            try:
                info = item.stat(follow_symlinks=False)
            except FileNotFoundError:
                continue  # A staged file was published or discarded during the scan.
            if stat.S_ISDIR(info.st_mode):
                total += _usage(Path(item.path))
            elif not stat.S_ISREG(info.st_mode):
                raise HistoryError("Unsafe file found in shared store.")
            total += max(info.st_size, info.st_blocks * 512)
    return total


class Store:
    def __init__(self, root: Path, store_id: str):
        self.root = root
        self.identity = _identity(store_id)
        self.marker = root / MARKER
        self.device = self._verify()
        self.remaining = 0
        self.locked = False

    def _verify(self) -> tuple[int, int]:
        _directory(self.root)
        info = self.marker.lstat()
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_size != len(self.identity)
            or self.marker.read_bytes() != self.identity
        ):
            raise HistoryError("Shared volume marker mismatch.")
        return info.st_dev, info.st_ino

    def verify(self) -> None:
        if self.device != self._verify():
            raise HistoryError("Shared volume changed during operation.")

    @contextmanager
    def writer(self):
        # One reservation at a time, including network acquisition. The OS
        # releases the lock on exit/crash. Any leftover bytes still count.
        with self.marker.open("r+b") as handle:
            fcntl.flock(handle, fcntl.LOCK_EX)
            self.verify()
            self.locked = True
            try:
                yield
            finally:
                self.remaining = 0
                self.locked = False
                fcntl.flock(handle, fcntl.LOCK_UN)

    def reserve(self, size: int, used: int | None = None) -> int:
        """Return managed usage. Pass it back, plus later writes, to skip rescanning the drive."""
        if not self.locked:
            raise HistoryError("Storage reservation requires a writer lock.")
        self.verify()
        used = _usage(self.root) if used is None else used
        _check_capacity(used, shutil.disk_usage(self.root).free, size)
        self.remaining = size
        return used

    def _path(self, key: str, create: bool = False) -> Path:
        relative = Path(key)
        if relative.is_absolute() or ".." in relative.parts or not relative.parts:
            raise HistoryError("Invalid dataset key.")
        self.verify()
        path = self.root
        for part in relative.parts[:-1]:
            path /= part
            if create:
                path.mkdir(exist_ok=True, mode=0o750)
            _directory(path)
        return path / relative.name

    @staticmethod
    def candidates(keys):
        return keys

    @staticmethod
    def map_sessions(operation, items):
        return list(map(operation, items))

    def ranges(self):
        return sorted(path.stem for path in (self.root / "manifests/massive/ranges").glob("*.json"))

    def stamp(self, key):
        info = self._path(key).lstat()
        return info.st_ino, info.st_ctime_ns, info.st_size

    def read(self, key: str, maximum: int) -> bytes:
        path = self._path(key)
        info = path.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_size > maximum:
            raise HistoryError("Invalid file in shared store.")
        return path.read_bytes()

    def publish(self, key: str, data: bytes) -> None:
        # Conservatively account for directory entries and block rounding.
        cost = len(data) + 65536
        if cost > self.remaining:
            raise HistoryError("Dataset exceeded its storage reservation.")
        _check_capacity(0, shutil.disk_usage(self.root).free, cost)
        path = self._path(key, create=True)
        if path.exists() or path.is_symlink():
            if self.read(key, len(data)) != data:
                raise HistoryError("Existing dataset conflicts with this revision.")
            return
        with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".partial-") as stage:
            stage.write(data)
            stage.flush()
            os.fsync(stage.fileno())
            stage.seek(0)
            if stage.read() != data:
                raise HistoryError("Staged dataset failed verification.")
            self.verify()
            os.chmod(stage.name, 0o640)
            os.link(stage.name, path)  # atomic, never replaces a pinned revision
            directory = os.open(path.parent, os.O_DIRECTORY)
            try:
                os.fsync(directory)
            finally:
                os.close(directory)
        self.remaining -= cost


def open_store(root, store_id):
    if config.R2_ROLE:
        from .r2 import R2Store

        return R2Store(store_id)
    return Store(root, store_id)


def status(root: Path, store_id: str) -> dict:
    result = {
        "ready": False,
        "used_bytes": None,
        "free_bytes": None,
        "limit_bytes": LIMIT,
        "routine_limit_bytes": ROUTINE_LIMIT,
    }
    try:
        store = open_store(root, store_id)
        if config.R2_ROLE:
            store.refresh_reader()
            used = store.usage()
            result.update(used_bytes=used)
            if used >= ROUTINE_LIMIT:
                raise HistoryError("Shared data reached the 450 GB routine limit.")
            result.update(
                ready=True,
                message="Cloudflare R2 above 350 GB."
                if used >= 350 * GB
                else "Cloudflare R2 verified.",
            )
            return result
        used = _usage(root)
        free = shutil.disk_usage(root).free
        store.verify()
        result.update(used_bytes=used, free_bytes=free)
        _check_capacity(used, free, 0)
        result.update(
            ready=True,
            message="Shared storage above 350 GB."
            if used >= 350 * GB
            else "Shared store verified.",
        )
    except HistoryError as error:
        result["message"] = str(error)
    except OSError:
        result["message"] = "Shared store unavailable. Check the registered volume."
    return result
