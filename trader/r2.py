"""Private paper store. The database elects one worker; its publishers share a lock."""

import base64
import hashlib
import json
import re
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from functools import lru_cache
from pathlib import Path

import boto3
import jwt
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError

from . import config
from .storage import MARKER, ROUTINE_LIMIT, HistoryError, _identity

PREFIX = "arcturus/paper/"
TRANSFERS = 20
READER = Path("/run/r2/reader.json")
LOCK = threading.Lock()


@contextmanager
def _safe():
    try:
        yield
    except (ClientError, BotoCoreError, OSError, ValueError, KeyError, TypeError, jwt.PyJWTError):
        raise HistoryError("Cloudflare R2 unavailable. Check the bucket and credentials.") from None


def _endpoint(settings):
    bucket = settings["bucket"]
    url = settings["s3-api"].rstrip("/").removesuffix("/" + bucket)
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]{1,61}[a-z0-9]", bucket) or not re.fullmatch(
        r"https://[a-f0-9]{32}(?:\.(?:eu|fedramp))?\.r2\.cloudflarestorage\.com", url
    ):
        raise HistoryError("Invalid Cloudflare R2 endpoint or bucket.")
    return url


def _reader(settings, now):
    # Cloudflare R2 local signing, scoped to reads inside this deployment.
    host = _endpoint(settings).removeprefix("https://")
    token = jwt.encode(
        {
            "sub": host.split(".")[0],
            "iss": settings["access-key"],
            "aud": host,
            "iat": now,
            "exp": now + 900,
            "bucket": settings["bucket"],
            "actions": ["GetObject", "HeadObject"],
            "paths": {"prefixPaths": [PREFIX], "objectPaths": []},
        },
        settings["secret-access-key"],
        algorithm="HS256",
    )
    return {
        "s3-api": settings["s3-api"],
        "bucket": settings["bucket"],
        "access-key": settings["access-key"],
        "secret-access-key": hashlib.sha256(token.encode()).hexdigest(),
        "session": base64.b64encode(("jwt/" + token).encode()).decode(),
        "expires": now + 900,
    }


@lru_cache(maxsize=2)
def _client(raw):
    settings = json.loads(raw)
    if not settings["access-key"] or not settings["secret-access-key"]:
        raise HistoryError("Missing R2 credentials.")
    return boto3.session.Session().client(
        "s3",
        region_name="auto",
        endpoint_url=_endpoint(settings),
        aws_access_key_id=settings["access-key"],
        aws_secret_access_key=settings["secret-access-key"],
        aws_session_token=settings.get("session"),
        config=Config(
            s3={"addressing_style": "path"},
            request_checksum_calculation="when_required",
            retries={"total_max_attempts": 3, "mode": "standard"},
            max_pool_connections=TRANSFERS + 4,
            connect_timeout=4,
            read_timeout=10,
        ),
    )


def _key(key):
    if any(part in ("", ".", "..") for part in key.split("/")) or "\\" in key:
        raise HistoryError("Invalid dataset key.")
    return PREFIX + key


class R2Store:
    def __init__(self, store_id, *, initialize=False):
        self.identity = _identity(store_id)
        self.writable = config.R2_ROLE == "writer"
        self.reservation_lock = threading.Lock()
        self.remaining = 0
        self.locked = False
        with _safe():
            raw = config.secret("r2") if self.writable else READER.read_text()
            self.settings = json.loads(raw)
            self.bucket = self.settings["bucket"]
            self.client = _client(raw)
        if initialize:
            if not self.writable or next(self._objects(), None) is not None:
                raise HistoryError("R2 registration requires an empty paper prefix.")
            self._put(MARKER, self.identity)
        self.verify()

    def refresh_reader(self):
        if not self.writable:
            return
        now = int(time.time())
        with _safe():
            if READER.exists():
                old = json.loads(READER.read_text())
                if old["expires"] > now + 300 and all(
                    old[key] == self.settings[key] for key in ("bucket", "s3-api", "access-key")
                ):
                    return
            with tempfile.NamedTemporaryFile(dir=READER.parent, delete=False) as handle:
                handle.write(json.dumps(_reader(self.settings, now)).encode())
            Path(handle.name).replace(READER)

    def verify(self):
        try:
            if self.read(MARKER, len(self.identity)) != self.identity:
                raise HistoryError("R2 store marker mismatch.")
        except FileNotFoundError:
            raise HistoryError("Missing R2 store marker. Check registration.") from None

    def _objects(self, subdir=""):
        with _safe():
            pages = self.client.get_paginator("list_objects_v2").paginate(
                Bucket=self.bucket, Prefix=PREFIX + subdir
            )
            for page in pages:
                yield from page.get("Contents", [])

    def candidates(self, keys):
        """List session manifests once for long ranges. Never infer absence from a partial list."""
        if len(keys) < TRANSFERS:
            return keys
        found = {}
        for count, obj in enumerate(self._objects("manifests/massive/sessions/"), 1):
            key = obj["Key"].removeprefix(PREFIX)
            if key in keys:
                found[key] = keys[key]
            # With a large library, bounded parallel GETs beat scanning the whole bucket.
            if count >= 1000 * max(2, len(keys) // (TRANSFERS * 2)):
                return keys
        return found

    @staticmethod
    def map_sessions(operation, items):
        # Wait for in-flight transfers even on failure before releasing the writer lock.
        with ThreadPoolExecutor(TRANSFERS, thread_name_prefix="r2") as pool:
            return list(pool.map(operation, items))

    def ranges(self):
        prefix = "manifests/massive/ranges/"
        return sorted(
            obj["Key"].removeprefix(PREFIX + prefix).removesuffix(".json")
            for obj in self._objects(prefix)
            if obj["Key"].endswith(".json")
        )

    def _fetch(self, method, key):
        try:
            return method(Bucket=self.bucket, Key=_key(key))
        except ClientError as exc:
            if exc.response["Error"]["Code"] in ("NoSuchKey", "404"):
                raise FileNotFoundError(key) from None
            raise HistoryError("Cloudflare R2 read failed.") from None
        except BotoCoreError:
            raise HistoryError("Cloudflare R2 connection failed.") from None

    def stamp(self, key):
        meta = self._fetch(self.client.head_object, key)
        return meta["ETag"], meta["LastModified"], meta["ContentLength"]

    def read(self, key, maximum):
        obj = self._fetch(self.client.get_object, key)
        with _safe(), obj["Body"] as body:
            if obj["ContentLength"] > maximum:
                raise HistoryError("R2 object exceeds size limit.")
            data = body.read(maximum + 1)
            if len(data) != obj["ContentLength"]:
                raise HistoryError("Incomplete R2 object.")
            return data

    @contextmanager
    def writer(self):
        if not self.writable:
            raise HistoryError("Read-only R2 access.")
        with LOCK:
            self.verify()
            self.locked = True
            try:
                yield
            finally:
                self.remaining = 0
                self.locked = False

    def usage(self):
        # Count every object, including interrupted publications. Reconcile periodically.
        with _usage_lock:
            used, checked = _usage.get(self.identity, (0, None))
            if checked is None or time.monotonic() - checked >= 900:
                used = sum(obj["Size"] for obj in self._objects())
                _usage[self.identity] = used, time.monotonic()
            return used

    def reserve(self, size, used=None):
        if not self.locked:
            raise HistoryError("Storage reservation requires a writer lock.")
        used = self.usage()
        if used + size >= ROUTINE_LIMIT:
            raise HistoryError("Shared data would reach the 450 GB routine limit.")
        self.remaining = size
        return used

    def _put(self, key, data):
        created = True
        with _safe():
            try:
                self.client.put_object(
                    Bucket=self.bucket, Key=_key(key), Body=data, IfNoneMatch="*"
                )
            except ClientError as exc:
                if exc.response["ResponseMetadata"]["HTTPStatusCode"] != 412 or key == MARKER:
                    raise
                created = False
        if self.read(key, len(data)) != data:
            raise HistoryError("R2 object conflicts with this revision.")
        return created

    def publish(self, key, data):
        cost = len(data) + 65536
        with self.reservation_lock:
            if not self.locked or key == MARKER or cost > self.remaining:
                raise HistoryError("R2 publication requires a sufficient reservation.")
            self.remaining -= cost
        try:
            if not self._put(key, data):
                with self.reservation_lock:
                    self.remaining += cost
                return
        except (HistoryError, OSError):
            with _usage_lock:
                _usage.pop(self.identity, None)
            raise
        with _usage_lock:
            if self.identity in _usage:
                used, checked = _usage[self.identity]
                _usage[self.identity] = used + len(data), checked


_usage_lock = threading.Lock()
_usage = {}
