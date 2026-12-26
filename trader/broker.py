"""Observation-only IBKR Client Portal Web API for one local gateway session."""

import hashlib
import http.client
import json
import re
import ssl
import time
from contextlib import closing
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from urllib.parse import urlsplit


class BrokerError(Exception):
    """Safe operator feedback. Never include a URL, broker message or raw ID."""


_LOGIN = "Sign in to IBKR Client Portal Gateway and complete MFA, then reconnect."
_MISMATCH = "Account mismatch. Check the selected IBKR account and deployment profile."
_INVALID = "Incomplete IBKR snapshot. Check the gateway session and reconcile again."
_MAX_RESPONSE = 8 * 1024 * 1024


def _require(condition, message=_INVALID):
    if not condition:
        raise BrokerError(message)


def _check_account(account: str, profile: str):
    # Personal accounts only. Reject ambiguous aliases and unsupported account types.
    prefix = {"live": "U", "paper": "DU"}.get(profile)
    _require(prefix and re.fullmatch(prefix + r"[0-9]{5,12}", account), _MISMATCH)


def _check_session(status: dict):
    _require(status.get("competing") is not True, "Resolve the competing IBKR session first.")
    _require(status.get("authenticated") is True and status.get("connected") is True, _LOGIN)
    _require(status.get("competing") is False)


def _check_selected(accounts: dict, account: str):
    ids = accounts.get("accounts")
    _require(isinstance(ids, list) and account in ids and accounts.get("selectedAccount") == account,
             _MISMATCH)


class _Gateway:
    """Allow only fixed observation routes. No redirects, proxies or cookie persistence."""

    def __init__(self, url: str, account: str, fingerprint: str | None):
        config_error = "Configure the local HTTPS Client Portal Gateway URL."
        try:
            target = urlsplit(url)
            self.host, self.port = target.hostname, target.port
        except ValueError:
            raise BrokerError(config_error) from None
        _require(
            target.scheme == "https"
            and self.host in ("127.0.0.1", "::1", "localhost", "host.docker.internal")
            and self.port != 0
            and target.username is None
            and not target.query and not target.fragment
            and target.path.rstrip("/") in ("", "/v1/api"),
            config_error,
        )
        self.pin = fingerprint.replace(":", "").lower() if fingerprint else None
        if self.pin is None:
            self.context = ssl.create_default_context()
        else:
            _require(re.fullmatch(r"[0-9a-f]{64}", self.pin),
                     "Configure the gateway certificate SHA-256 fingerprint.")
            # With a self-signed gateway the exact leaf pin replaces CA validation.
            # Check the peer on the connected socket before sending any HTTP bytes.
            self.context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
            self.context.check_hostname = False
            self.context.verify_mode = ssl.CERT_NONE

        self.routes = {
            "status": "iserver/auth/status",
            "accounts": "iserver/accounts",
            "portfolio": "portfolio/accounts",
            "summary": f"portfolio/{account}/summary",
            "ledger": f"portfolio/{account}/ledger",
            "positions": f"portfolio/{account}/positions/{{page}}",
            "orders": f"iserver/account/orders?accountId={account}",
            "fills": f"iserver/account/trades?accountId={account}",
        }
        self.next_request = 0.0
        self.deadline = time.monotonic() + 20

    def read(self, name: str, page: int = 0):
        _require(type(page) is int and page >= 0)
        path = "/v1/api/" + self.routes[name].format(page=page)
        method = "POST" if name == "status" else "GET"
        # Stay below the gateway's ten requests per second, even over loopback.
        time.sleep(max(0, self.next_request - time.monotonic()))
        self.next_request = time.monotonic() + 0.11
        remaining = self.deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError
        with closing(http.client.HTTPSConnection(
            self.host, self.port, context=self.context, timeout=min(5, remaining)
        )) as conn:
            conn.connect()
            if self.pin:
                cert = conn.sock.getpeercert(binary_form=True)
                _require(hashlib.sha256(cert).hexdigest() == self.pin,
                         "IBKR certificate mismatch. Verify the gateway fingerprint locally.")
            conn.request(method, path, headers={"Accept": "application/json"})
            with conn.getresponse() as response:
                _require(response.status not in (401, 403) and not 300 <= response.status < 400, _LOGIN)
                _require(response.status != 429, "IBKR pacing limit reached. Wait before reconciling.")
                _require(response.status == 200, "IBKR gateway unavailable. Check the session.")
                data = response.read(_MAX_RESPONSE + 1)
                _require(len(data) <= _MAX_RESPONSE)
        result = json.loads(data, parse_float=Decimal)
        _require(isinstance(result, (dict, list)))
        if isinstance(result, dict):
            _require(not result.get("error"))
        return result
