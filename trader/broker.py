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

from .accounts import redact_accounts, valid_account


class BrokerError(Exception):
    """Safe operator feedback. Never include a URL, broker message or raw ID."""


class _StatusUnauthorized(BrokerError):
    """Brokerage status returned 401, but the portal login may still be valid."""


_LOGIN = "Sign in to IBKR Client Portal Gateway and complete MFA, then reconnect."
_PENDING = "IBKR brokerage session is not ready. Wait a few seconds, then reconnect."
_COMPETING = "Resolve the competing IBKR session first."
_MISMATCH = "Account mismatch. Check the selected IBKR account and deployment profile."
_INVALID = "Incomplete IBKR snapshot. Check the gateway session and reconcile again."
_MAX_RESPONSE = 8 * 1024 * 1024


def _require(condition, message=_INVALID):
    if not condition:
        raise BrokerError(message)


def _check_account(account: str, profile: str):
    # Personal accounts only. Reject ambiguous aliases and unsupported account types.
    _require(valid_account(account, profile), _MISMATCH)


def _check_session(
    *, authenticated=None, connected=None, competing=None, established=True, **_metadata
):
    _require(competing is not True, _COMPETING)
    _require(authenticated is True and connected is True, _LOGIN)
    _require(competing is False)
    _require(established is True, _PENDING)


def _check_selected(accounts: dict, account: str):
    ids = accounts.get("accounts")
    _require(
        isinstance(ids, list) and account in ids and accounts.get("selectedAccount") == account,
        _MISMATCH,
    )


class _Gateway:
    """Fixed observation and session routes. No redirects, proxies or cookie persistence."""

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
            and not target.query
            and not target.fragment
            and target.path.rstrip("/") in ("", "/v1/api"),
            config_error,
        )
        self.pin = fingerprint.replace(":", "").lower() if fingerprint else None
        if self.pin is None:
            self.context = ssl.create_default_context()
        else:
            _require(
                re.fullmatch(r"[0-9a-f]{64}", self.pin),
                "Configure the gateway certificate SHA-256 fingerprint.",
            )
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
            "usd_aud": "iserver/exchangerate?source=USD&target=AUD",
            "positions": f"portfolio/{account}/positions/{{page}}",
            "orders": f"iserver/account/orders?accountId={account}",
            "fills": f"iserver/account/trades?accountId={account}",
        }
        self.next_request = 0.0
        self.deadline = time.monotonic() + 20

    def read(self, name: str, page: int = 0):
        _require(type(page) is int and page >= 0)
        if name not in self.routes:
            raise KeyError(name)
        return self._request(name, page)

    def initialize(self):
        # Never displace another IBKR session, even if it started after our status check.
        result = self._request("initialize", 0)
        _require(result.get("competing") is not True, _COMPETING)
        time.sleep(2)  # IBKR requires a pause before the next /iserver call.

    def _request(self, name, page):
        if name == "initialize":
            method = "POST"
            path = "/v1/api/iserver/auth/ssodh/init"
            body = b'{"publish":true,"compete":false}'
        else:
            method = "POST" if name == "status" else "GET"
            path = "/v1/api/" + self.routes[name].format(page=page)
            body = None
        # Stay below the gateway's ten requests per second, even over loopback.
        time.sleep(max(0, self.next_request - time.monotonic()))
        self.next_request = time.monotonic() + 0.15
        remaining = self.deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError
        with closing(
            http.client.HTTPSConnection(
                self.host, self.port, context=self.context, timeout=min(5, remaining)
            )
        ) as conn:
            conn.connect()
            if self.pin:
                cert = conn.sock.getpeercert(binary_form=True)
                _require(
                    hashlib.sha256(cert).hexdigest() == self.pin,
                    "IBKR certificate mismatch. Verify the gateway fingerprint locally.",
                )
            # IBKR can return HTTP 403 for requests without a User-Agent, even after login.
            headers = {"Accept": "application/json", "User-Agent": "ArcturusTrader/0.1.0"}
            if body is not None:
                headers["Content-Type"] = "application/json"
            conn.request(method, path, body=body, headers=headers)
            with conn.getresponse() as response:
                if name == "status" and response.status == 401:
                    raise _StatusUnauthorized(_LOGIN)
                _require(
                    response.status not in (401, 403) and not 300 <= response.status < 400, _LOGIN
                )
                _require(
                    response.status != 429, "IBKR pacing limit reached. Wait before reconciling."
                )
                if name == "usd_aud" and response.status != 200:
                    # A missing conversion blocks new entries, not account reconciliation.
                    return {}
                if name == "initialize" and response.status != 200:
                    # Recognize only the documented error. Never forward broker text.
                    if response.status == 500:
                        try:
                            failure = json.loads(response.read(4096))
                        except (ValueError, RecursionError):
                            failure = None
                        if failure == {"error": "failed to generate sso dh token"}:
                            raise BrokerError(
                                "IBKR could not issue a paper sign-in token (HTTP 500). "
                                "Check your paper credentials and sign in again at the gateway."
                            )
                    raise BrokerError(
                        f"IBKR could not start the paper brokerage session (HTTP {response.status}). "
                        "Check IBKR service availability, then reconnect."
                    )
                _require(response.status == 200, "IBKR gateway unavailable. Check the session.")
                data = response.read(_MAX_RESPONSE + 1)
                _require(len(data) <= _MAX_RESPONSE)
        try:
            result = json.loads(data, parse_float=Decimal)
        except ValueError:
            if name == "usd_aud":
                return {}
            raise
        if name == "usd_aud":
            return result if isinstance(result, dict) and not result.get("error") else {}
        _require(isinstance(result, (dict, list)))
        if isinstance(result, dict):
            _require(not result.get("error"))
        return result


def _number(value) -> str | None:
    """Financial amounts cross the JSON boundary as exact decimal strings."""
    if value is None or value == "":
        return None
    try:
        amount = Decimal(str(value))
    except InvalidOperation:
        return None
    # IBKR uses the maximum double as a sentinel in some price fields.
    if not amount.is_finite() or abs(amount.adjusted()) > 100:
        return None
    return format(amount, "f")


def _label(value) -> str | None:
    if value is None or value == "":
        return None
    _require(isinstance(value, (str, int)))
    return redact_accounts(str(value))


def _trade_time(epoch_ms) -> str | None:
    if epoch_ms is None:
        return None
    return datetime.fromtimestamp(int(epoch_ms) / 1000, UTC).isoformat()


def _rows(rows, account: str):
    """The session can see multiple accounts. Scope requests AND check each result."""
    _require(isinstance(rows, list))
    for row in rows:
        _require(isinstance(row, dict))
        owner = row.get("acctId") or row.get("acct") or row.get("accountCode") or row.get("account")
        _require(owner == account, _MISMATCH)
        yield row


def _positions(gateway: _Gateway, account: str):
    result = []
    seen = set()
    for page in range(100):
        rows = gateway.read("positions", page)
        for row in _rows(rows, account):
            contract = row["conid"]
            _require(contract and contract not in seen)
            seen.add(contract)
            result.append(
                {
                    "symbol": _label(row.get("ticker") or row.get("contractDesc") or contract),
                    "quantity": _number(row["position"]),
                    "avg_price": _number(row.get("avgPrice", row.get("avgCost"))),
                    "market_price": _number(row.get("mktPrice")),
                    "market_value": _number(row.get("mktValue")),
                    "currency": _label(row.get("currency")),
                    "unrealized_pnl": _number(row.get("unrealizedPnl")),
                }
            )
        if len(rows) < 100:
            return result
    raise BrokerError("IBKR positions exceeded the observation limit. Inspect IBKR directly.")


def _orders(gateway: _Gateway, account: str):
    response = gateway.read("orders")
    _require(
        response.get("snapshot") is True,
        "IBKR orders still loading. Wait a few seconds, then reconcile again.",
    )
    return [
        {
            "order_id": _label(row["orderId"]),
            "client_ref": _label(row.get("order_ref") or row.get("cOID") or row.get("orderRef")),
            "conid": _label(row.get("conid")),
            "stop_price": _number(row.get("auxPrice") or row.get("stopPrice") or row.get("price")),
            "symbol": _label(row.get("ticker") or row.get("conid")),
            "side": _label(row.get("side")),
            "type": _label(row.get("orderType")),
            "status": _label(row.get("status")),
            "quantity": _number(row.get("totalSize")),
            "filled": _number(row.get("filledQuantity")),
            "remaining": _number(row.get("remainingQuantity")),
            "price": _number(row.get("price")),
            "currency": _label(row.get("currency")),
        }
        for row in _rows(response["orders"], account)
    ]


def _fills(gateway: _Gateway, account: str):
    return [
        {
            "execution_id": _label(row["execution_id"]),
            "order_id": _label(row.get("order_id") or row.get("orderId")),
            "client_ref": _label(row.get("order_ref") or row.get("orderRef")),
            "symbol": _label(row.get("symbol") or row.get("conid")),
            "side": _label(row.get("side")),
            "quantity": _number(row.get("size")),
            "price": _number(row.get("price")),
            "commission": _number(row.get("commission")),
            "currency": _label(row.get("currency")),
            "time": _trade_time(row.get("trade_time_r")),
        }
        for row in _rows(gateway.read("fills"), account)
    ]


def _portfolio(gateway: _Gateway, account: str):
    # /portfolio/accounts must be requested before portfolio endpoints.
    portfolio = gateway.read("portfolio")
    _require(isinstance(portfolio, list))
    matched = [row for row in portfolio if (row.get("accountId") or row.get("id")) == account]
    _require(len(matched) == 1, _MISMATCH)
    return matched[0]


def _balances(gateway: _Gateway, account: str, portfolio: dict):
    summary = gateway.read("summary")
    ledger = gateway.read("ledger")
    base = ledger["BASE"]
    for row in ledger.values():
        _require(row.get("acctcode", account) == account, _MISMATCH)

    def amount(field):
        item = summary.get(field, {})
        return None if item.get("isNull") else _number(item.get("amount"))

    net = amount("netliquidation")
    _require(net is not None)
    return {
        "currency": _label(portfolio.get("currency") or summary["netliquidation"].get("currency")),
        "net_liquidation": net,
        "available_funds": amount("availablefunds"),
        "buying_power": amount("buyingpower"),
        "realized_pnl": _number(base.get("realizedpnl")),
        "unrealized_pnl": _number(base.get("unrealizedpnl")),
        "cash": [
            {
                "currency": _label(currency),
                "balance": _number(row.get("cashbalance")),
                "fx_rate": _number(row.get("exchangerate")),
            }
            for currency, row in ledger.items()
            if currency != "BASE"
        ],
    }


def observe(
    url: str, account: str, profile: str, fingerprint: str | None = None, *, connect=False
) -> dict:
    """Obtain a fresh, all-or-nothing observation. Never select accounts or switch sessions."""
    try:
        profile = profile.lower()
        _check_account(account, profile)
        gateway = _Gateway(url, account, fingerprint)
        started = datetime.now(UTC)
        portfolio = None
        try:
            status = gateway.read("status")
        except _StatusUnauthorized:
            if not connect or profile != "paper":
                raise
            # A fresh portal login can see the paper account before brokerage status is ready.
            portfolio = _portfolio(gateway, account)
            try:
                status = gateway.read("status")
            except _StatusUnauthorized:
                raise BrokerError(_PENDING) from None
        if (
            connect
            and profile == "paper"
            and status.get("authenticated") is False
            and status.get("competing") is False
            and type(status.get("connected")) is bool
        ):
            # Portfolio access proves the gateway login can see this exact paper account.
            if portfolio is None:
                portfolio = _portfolio(gateway, account)
            gateway.initialize()
            status = gateway.read("status")
            _require(status.get("competing") is not True, _COMPETING)
            if (
                status.get("authenticated") is False
                and status.get("fail")
                == "Force compete capability must be used together with compete flag"
            ):
                raise BrokerError(
                    "IBKR rejected the paper connection with compete=false. "
                    "Arcturus will not take over another session. Check the paper login in IBKR."
                )
            _require(status.get("authenticated") is True, _PENDING)
        _check_session(**status)
        _check_selected(gateway.read("accounts"), account)
        # IBKR permits one portfolio/accounts request per five seconds.
        if portfolio is None:
            portfolio = _portfolio(gateway, account)
        snapshot = {
            "account": "••••" + account[-4:],
            "profile": profile,
            "synced_at": started.isoformat(),
            **_balances(gateway, account, portfolio),
            "positions": _positions(gateway, account),
            "orders": _orders(gateway, account),
            "fills": _fills(gateway, account),
        }
        # IBKR may omit currencies with no cash balance. Keep FX separate from holdings.
        if profile == "paper" and snapshot["currency"] in ("AUD", "USD"):
            other = "USD" if snapshot["currency"] == "AUD" else "AUD"
            if not any(
                row["currency"] == other and Decimal(row["fx_rate"] or 0) > 0
                for row in snapshot["cash"]
            ):
                try:
                    rate = _number(gateway.read("usd_aud").get("rate"))
                except TimeoutError:
                    rate = None
                if rate and Decimal(rate) > 0:
                    snapshot["usd_aud"] = rate
        # Discard the whole observation on a mid-read session or account change.
        _check_selected(gateway.read("accounts"), account)
        _check_session(**gateway.read("status"))
        _require(time.monotonic() <= gateway.deadline, "IBKR snapshot expired. Reconcile again.")
        return snapshot
    except ssl.SSLError:
        raise BrokerError(
            "IBKR TLS check failed. Verify the gateway certificate or SHA-256 pin."
        ) from None
    except TimeoutError:
        raise BrokerError("IBKR gateway timed out. Check IBKR directly and reconnect.") from None
    except (OSError, http.client.HTTPException):
        raise BrokerError(
            "Cannot reach IBKR Client Portal Gateway. Check the gateway and URL."
        ) from None
    except (
        ValueError,
        TypeError,
        KeyError,
        AttributeError,
        OverflowError,
        RecursionError,
        InvalidOperation,
    ):
        raise BrokerError(_INVALID) from None
