"""Aggregate sparse TWS price and cumulative volume ticks by UTC receipt time."""

import re
from datetime import timedelta
from decimal import Decimal, InvalidOperation

from .broker import BrokerError

MAX_AGE = 5
FIELDS = ("last", "bid", "ask", "volume")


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
        self.volume_at = None
        self.prices = {}
        self.current = None

    def quote(self):
        last, bid, ask = (self.prices.get(field, (None, None)) for field in ("last", "bid", "ask"))
        times = (last[1], bid[1], ask[1])
        return {
            "symbol": self.symbol,
            "conid": self.conid,
            "last": _text(last[0]),
            "bid": _text(bid[0]),
            "ask": _text(ask[0]),
            "at": min(times).isoformat() if all(times) else None,
            "updated_at": self.at.isoformat() if self.at else None,
            "volume_at": self.volume_at.isoformat() if self.volume_at else None,
            "realtime": self.code == 1 and self.verified,
        }

    def update(self, packet, now, session):
        if packet["conid"] != self.conid or packet["symbol"] != self.symbol:
            raise BrokerError("IBKR contract and symbol disagree.")
        self.verified = True
        self.code = packet["mode"]
        at = packet["at"]
        usable = (
            self.verified
            and self.code == 1
            and _recent(now, at)
            and (self.watermark is None or self.watermark <= at)
            and at <= now
        )
        previous = self.at
        self.at = at if usable else None
        if not usable:
            self.volume = None
            self.volume_at = None
            self.prices.clear()
            if self.current:
                self.current.reject("invalid_stream")
            return None
        self.watermark = at
        for field in ("last", "bid", "ask"):
            if field in packet:
                price = _number(packet[field])
                if price:
                    self.prices[field] = (price, at)
                else:
                    self.prices.pop(field, None)

        delta = None
        if "volume" in packet:
            volume = _number(packet["volume"])
            if volume is not None and self.volume is not None:
                delta = (volume - self.volume) * self.multiplier
            self.volume = volume
            self.volume_at = at if volume is not None else None
        if not session or not session[0] <= at < session[1]:
            return None
        minute = at.replace(second=0, microsecond=0)
        closed = None
        if self.current is None or minute != self.current.at:
            closed = self.close()
            self.current = Minute(minute)
        bar = self.current
        if not _recent(at, previous):
            bar.reject("tick_gap")
        # A correction is a new baseline. Never subtract shares or price a reset as a trade.
        if "volume" in packet and (delta is None or delta < 0):
            bar.reject("volume_reset" if delta is None else "volume_correction")
        price, price_at = self.prices.get("last", (None, None))
        if delta and delta > 0:
            bar.observed += delta
            if price and _recent(at, price_at):
                bar.trade(price, delta)
            else:
                bar.reject("stale_last")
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
            bar.reject("end_gap")
        return self.symbol, bar


class Minute:
    """Sampled last price weighted by changes in cumulative share count."""

    def __init__(self, at):
        self.at = at
        self.last_update = None
        self.complete = True
        self.faults = set()
        self.events = []
        self.open = self.high = self.low = self.close = None
        self.volume = self.value = self.observed = Decimal(0)

    def reject(self, fault):
        self.complete = False
        self.faults.add(fault)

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
