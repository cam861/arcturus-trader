"""Optional IBKR spot midpoint for virtual books only. No account changes."""

import asyncio
import time
from decimal import Decimal
from math import isfinite

from ib_async import Forex, RequestError

from . import config


class ForwardFX:
    def __init__(self, ib):
        self.ib = ib
        self.ticker = None
        self.times = {}
        self.retry_after = 0.0
        self.generation = 0

    def reset(self, *, dropped=False):
        self.generation += 1
        self.times.clear()
        if dropped and self.ticker is not None:
            old, self.ticker = self.ticker, None
            old.updateEvent.clear()
            wrapper = self.ib.wrapper
            req_id = wrapper.endTicker(old, "mktData")
            wrapper.reqId2Ticker.pop(req_id, None)
            wrapper.tickers.pop(hash(old.contract), None)
            self.retry_after = 0

    def update(self, ticker):
        if ticker is not self.ticker:
            return
        if ticker.marketDataType != 1 or any(t.tickType in (66, 67, 69, 70) for t in ticker.ticks):
            self.times.clear()
            return
        for tick in ticker.ticks:
            if tick.tickType in (1, 2):
                self.times[tick.tickType] = time.monotonic()
            elif tick.tickType in (0, 3) and not tick.size:
                self.times.pop(1 if tick.tickType == 0 else 2, None)

    def rate(self):
        t = self.ticker
        now = time.monotonic()
        if t is None or t.marketDataType != 1:
            self.times.clear()
            return None
        # The engine separately expires the entire broker snapshot after 35 s.
        if not all(k in self.times and 0 <= now - self.times[k] <= 25 for k in (1, 2)):
            return None
        if not all(isfinite(x) and x > 0 for x in (t.bid, t.ask, t.bidSize, t.askSize)):
            return None
        bid, ask = Decimal(str(t.bid)), Decimal(str(t.ask))
        if ask < bid or ask > bid * Decimal("1.005"):
            return None
        return str(Decimal(2) / (bid + ask))

    async def supplement(self, snapshot):
        if not config.FORWARD or config.LIVE or snapshot.get("usd_aud"):
            return
        now = time.monotonic()
        if self.ticker is None and now >= self.retry_after:
            self.retry_after = now + 60
            generation = self.generation
            try:
                rows = await asyncio.wait_for(
                    self.ib.reqContractDetailsAsync(Forex("AUDUSD")), timeout=2
                )
                if generation != self.generation or len(rows) != 1:
                    return
                c = rows[0].contract
                if not c.conId or (c.secType, c.symbol, c.currency) != ("CASH", "AUD", "USD"):
                    return
                ticker = self.ib.reqMktData(Forex("AUDUSD", conId=c.conId))
            except (TimeoutError, RequestError, ValueError, ConnectionError):
                return
            ticker.marketDataType = 0
            self.ticker = ticker
            ticker.updateEvent += self.update
        rate = self.rate()
        if rate:
            snapshot["usd_aud"] = rate
            snapshot["fx_source"] = "ibkr-audusd-midpoint-simulation"
