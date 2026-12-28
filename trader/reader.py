"""Read-only exports over a private worker socket. The web process has no S3 keys."""

import re
from functools import cache

import httpx
import uvicorn
from fastapi import FastAPI, HTTPException, Response

from .history import MAX_PART, MAX_RANGE
from .storage import HistoryError, Store

SOCKET = "/run/exports/reader.sock"
app = FastAPI(openapi_url=None, docs_url=None, redoc_url=None)


@app.get("/objects/{key:path}")
def read_object(key: str):
    if re.fullmatch(r"manifests/massive/ranges/[a-f0-9]{64}\.json", key):
        limit = MAX_RANGE
    elif re.fullmatch(
        r"market-data/massive/stocks-(day|minute)/date=\d{4}-\d\d-\d\d/[a-f0-9]{64}\.parquet", key
    ):
        limit = MAX_PART
    else:
        raise HTTPException(404)
    try:
        return Response(Store().read(key, limit), media_type="application/octet-stream")
    except (HistoryError, OSError):
        raise HTTPException(503, "S3 object unavailable.") from None


def serve():
    uvicorn.run(app, uds=SOCKET, access_log=False, proxy_headers=False, log_config=None)


@cache
def _client():
    return httpx.Client(
        transport=httpx.HTTPTransport(uds=SOCKET), base_url="http://worker", timeout=60
    )


class WebReader:
    map_sessions = staticmethod(Store.map_sessions)

    @staticmethod
    def read(key, maximum):
        try:
            response = _client().get("/objects/" + key)
            if response.is_success and len(response.content) <= maximum:
                return response.content
        except httpx.HTTPError:
            pass
        raise HistoryError("Cannot read S3 data. Check the worker and storage health.")
