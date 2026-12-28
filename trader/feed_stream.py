"""Read-only IBKR Client Portal quote stream. Nothing here accepts a broker command."""

import hashlib
import json
import re
import ssl
from datetime import UTC, datetime, timedelta
from decimal import Decimal, InvalidOperation

from websockets.sync.client import connect

from .broker import BrokerError, _Gateway

MAX_AGE = 5
FIELDS = ("55", "6509", "31", "84", "86", "7762")


class _Pinned:
    """Authenticate the actual TLS socket before the HTTP upgrade is sent."""

    def __init__(self, gateway):
        self.gateway = gateway

    def wrap_socket(self, sock, server_hostname):
        secure = self.gateway.context.wrap_socket(sock, server_hostname=server_hostname)
        if hashlib.sha256(secure.getpeercert(binary_form=True)).hexdigest() != self.gateway.pin:
            secure.close()
            raise ssl.SSLError("IBKR certificate mismatch.")
        return secure


def stream(url, fingerprint):
    gateway = _Gateway(url, "", fingerprint)
    host = f"[{gateway.host}]" if ":" in gateway.host else gateway.host
    endpoint = f"wss://{host}:{gateway.port or 443}/v1/api/ws"
    return connect(
        endpoint,
        ssl=_Pinned(gateway) if gateway.pin else gateway.context,
        proxy=None,
        user_agent_header="ArcturusTrader/0.1.0",
        compression=None,
        max_size=1_048_576,
        open_timeout=5,
        close_timeout=2,
        ping_interval=15,
        ping_timeout=10,
    )


def subscribe(conid):
    if not re.fullmatch(r"[1-9]\d{0,11}", conid):
        raise BrokerError("Invalid IBKR contract ID.")
    return "smd+" + conid + "+" + json.dumps({"fields": FIELDS}, separators=(",", ":"))


def unsubscribe(conid):
    if not re.fullmatch(r"[1-9][0-9]{0,11}", conid):
        raise BrokerError("Invalid IBKR contract ID.")
    return f"umd+{conid}+{{}}"


def realtime(code):
    # The first character identifies real-time, delayed, frozen or no subscription.
    return isinstance(code, str) and bool(re.fullmatch(r"R[PBpvd]*", code))


def _number(value):
    try:
        text = str(value)
        if len(text) > 64 or not re.fullmatch(
            r"(?:[0-9]+|[0-9]{1,3}(?:,[0-9]{3})+)(?:\.[0-9]+)?", text
        ):
            return None
        number = Decimal(text.replace(",", ""))
    except InvalidOperation:
        return None
    # Never treat "C" (previous close), abbreviated volume or a sentinel as current.
    return number if number.is_finite() and 0 <= number < 10**16 else None


def _text(value):
    return format(value, "f") if value is not None else None


def _recent(now, at):
    return at is not None and -1 <= (now - at).total_seconds() <= MAX_AGE


class Book:
    """IBKR sends sparse updates. Each side's age advances only on a real update."""

    def __init__(self, symbol, conid, multiplier):
        self.symbol = symbol
        self.conid = conid
        self.multiplier = multiplier
        self.verified = False
        self.code = None
        self.at = None
        self.watermark = None
        self.volume = None
        self.prices = {}
        self.current = None

    def quote(self):
        last, bid, ask = (self.prices.get(field, (None, None)) for field in ("31", "84", "86"))
        times = (last[1], bid[1], ask[1])
        return {
            "symbol": self.symbol,
            "conid": self.conid,
            "last": _text(last[0]),
            "bid": _text(bid[0]),
            "ask": _text(ask[0]),
            "at": min(times).isoformat() if all(times) else None,
            "updated_at": self.at.isoformat() if self.at else None,
            "realtime": realtime(self.code) and self.verified,
        }

    def update(self, packet, now, session):
        if packet.get("topic") != "smd+" + self.conid:
            raise BrokerError("IBKR contract topic mismatch.")
        if "55" in packet:
            if packet["55"] != self.symbol:
                raise BrokerError("IBKR contract and symbol disagree.")
            self.verified = True
        if "6509" in packet:
            self.code = packet["6509"]
        stamp = packet.get("_updated")
        at = datetime.fromtimestamp(stamp / 1000, UTC) if type(stamp) is int else None
        usable = (
            self.verified
            and realtime(self.code)
            and _recent(now, at)
            and (self.watermark is None or self.watermark <= at)
            and at <= now
        )
        previous = self.at
        self.at = at if usable else None
        if not usable:
            self.volume = None
            self.prices.clear()
            if self.current:
                self.current.complete = False
            return None
        self.watermark = at
        for field in ("31", "84", "86"):
            if field in packet:
                price = _number(packet[field])
                if price:
                    self.prices[field] = (price, at)
                else:
                    self.prices.pop(field, None)

        delta = None
        if "7762" in packet:
            volume = _number(packet["7762"])
            if volume is not None and self.volume is not None:
                delta = (volume - self.volume) * self.multiplier
            self.volume = volume
        if not session or not session[0] <= at < session[1]:
            return None
        minute = at.replace(second=0, microsecond=0)
        closed = None
        if self.current is None or minute != self.current.at:
            closed = self.close()
            self.current = Minute(minute)
        bar = self.current
        if not _recent(at, previous) or ("7762" in packet and (delta is None or delta < 0)):
            bar.complete = False
        price, price_at = self.prices.get("31", (None, None))
        if delta and delta > 0:
            if price and _recent(at, price_at):
                bar.trade(price, delta)
            else:
                bar.complete = False
        bar.last_update = at
        # Explicit allowlist avoids retaining raw messages with session metadata.
        if len(bar.events) >= 1024:
            raise BrokerError("IBKR update count exceeded the recording limit.")
        bar.events.append(
            {
                "symbol": self.symbol,
                "conid": self.conid,
                "at": at.isoformat(),
                "received": now.isoformat(),
                "delta_shares": _text(delta),
                "price": _text(price),
                "availability": self.code,
                "fields": {f: str(packet[f]) for f in FIELDS if f in packet},
            }
        )
        return closed

    def close(self):
        bar = self.current
        self.current = None
        if bar is None:
            return None
        if not _recent(bar.at + timedelta(minutes=1), bar.last_update):
            bar.complete = False
        return self.symbol, bar


class Minute:
    """Sampled last price weighted by changes in cumulative share count."""

    def __init__(self, at):
        self.at = at
        self.last_update = None
        self.complete = True
        self.events = []
        self.open = self.high = self.low = self.close = None
        self.volume = self.value = Decimal(0)

    def trade(self, price: Decimal, volume: Decimal):
        if self.open is None:
            self.open = self.low = self.high = price
        self.low = min(self.low, price)
        self.high = max(self.high, price)
        self.close = price
        self.volume += volume
        self.value += price * volume

    def values(self):
        return (
            self.open,
            self.high,
            self.low,
            self.close,
            self.volume,
            self.value / self.volume if self.volume else None,
            self.complete and self.volume > 0,
        )


def decode(message):
    packet = json.loads(message, parse_float=Decimal)
    if not isinstance(packet, dict):
        raise BrokerError("Invalid IBKR streaming response.")
    if packet.get("topic") == "sts" and packet.get("args", {}).get("authenticated") is False:
        raise BrokerError("IBKR authentication expired. Reconnect at the gateway.")
    if packet.get("error") or packet.get("topic") == "error":
        raise BrokerError("IBKR rejected a feed request. Check permissions and contracts.")
    return packet
