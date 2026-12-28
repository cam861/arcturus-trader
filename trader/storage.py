"""S3 market data. One publishing worker per profile, elected by PostgreSQL."""

import hashlib
import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from functools import cache
from urllib.parse import urlsplit

import boto3
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError

from . import config

PREFIX = f"arcturus/{config.PROFILE}/"
GB = 1_000_000_000
LIMIT = 500 * GB
ROUTINE_LIMIT = 450 * GB
TRANSFERS = 20
LOCK = threading.Lock()


class HistoryError(Exception):
    """A message safe to display to the operator."""


@contextmanager
def _safe():
    try:
        yield
    except (ClientError, BotoCoreError, OSError, ValueError, KeyError, TypeError):
        raise HistoryError("S3 unavailable. Check the endpoint, bucket and credentials.") from None


def _endpoint(settings):
    bucket = settings["bucket"]
    url = settings["endpoint"].rstrip("/").removesuffix("/" + bucket)
    parsed = urlsplit(url)
    if (
        not bucket
        or "/" in bucket
        or not parsed.hostname
        or parsed.username is not None
        or parsed.password is not None
        or parsed.query
        or parsed.fragment
        or parsed.scheme not in ("https", "http")
        or (
            parsed.scheme == "http"
            and parsed.hostname not in ("localhost", "127.0.0.1", "::1", "rustfs")
        )
    ):
        raise HistoryError("Use an HTTPS S3 endpoint or a local RustFS endpoint.")
    return url


def _client(settings):
    if not settings["access_key"] or not settings["secret"]:
        raise HistoryError("Missing S3 credentials.")
    return boto3.session.Session().client(
        "s3",
        region_name=settings.get("region") or "us-east-1",
        endpoint_url=_endpoint(settings),
        aws_access_key_id=settings["access_key"],
        aws_secret_access_key=settings["secret"],
        config=Config(
            signature_version="s3v4",
            s3={"addressing_style": "path"},
            request_checksum_calculation="when_required",
            retries={"total_max_attempts": 3, "mode": "standard"},
            max_pool_connections=TRANSFERS + 4,
            connect_timeout=4,
            read_timeout=10,
        ),
    )


@cache
def _connection():
    with _safe():
        settings = json.loads(config.secret("s3"))
        identity = hashlib.sha256(
            f"{_endpoint(settings)}/{settings['bucket']}/{PREFIX}".encode()
        ).hexdigest()
        return _client(settings), settings["bucket"], identity


def _key(key):
    if any(part in ("", ".", "..") for part in key.split("/")) or "\\" in key:
        raise HistoryError("Invalid dataset key.")
    return PREFIX + key


class Store:
    def __init__(self):
        self.client, self.bucket, self.identity = _connection()
        self.reservation_lock = threading.Lock()
        self.remaining = 0
        self.locked = False

    def verify(self):
        with _safe():
            self.client.head_bucket(Bucket=self.bucket)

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
        with ThreadPoolExecutor(TRANSFERS, thread_name_prefix="s3") as pool:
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
            raise HistoryError("S3 read failed.") from None
        except BotoCoreError:
            raise HistoryError("S3 connection failed.") from None

    def stamp(self, key):
        meta = self._fetch(self.client.head_object, key)
        return meta["ETag"], meta["LastModified"], meta["ContentLength"]

    def read(self, key, maximum):
        obj = self._fetch(self.client.get_object, key)
        with _safe(), obj["Body"] as body:
            if obj["ContentLength"] > maximum:
                raise HistoryError("S3 object exceeds size limit.")
            data = body.read(maximum + 1)
            if len(data) != obj["ContentLength"]:
                raise HistoryError("Incomplete S3 object.")
            return data

    @contextmanager
    def writer(self):
        with LOCK:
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

    def reserve(self, size):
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
                if exc.response["ResponseMetadata"]["HTTPStatusCode"] != 412:
                    raise
                created = False
        if self.read(key, len(data)) != data:
            raise HistoryError("S3 object conflicts with this revision.")
        return created

    def publish(self, key, data):
        cost = len(data) + 65536
        with self.reservation_lock:
            if not self.locked or cost > self.remaining:
                raise HistoryError("S3 publication requires a sufficient reservation.")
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


def status() -> dict:
    result = {
        "ready": False,
        "used_bytes": None,
        "limit_bytes": LIMIT,
        "routine_limit_bytes": ROUTINE_LIMIT,
    }
    try:
        store = Store()
        store.verify()
        used = store.usage()
        result["used_bytes"] = used
        if used >= ROUTINE_LIMIT:
            raise HistoryError("Shared data reached the 450 GB routine limit.")
        result.update(
            ready=True,
            message="S3 storage above 350 GB." if used >= 350 * GB else "S3 storage verified.",
        )
    except HistoryError as error:
        result["message"] = str(error)
    return result
