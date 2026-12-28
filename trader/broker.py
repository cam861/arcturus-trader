"""One account and one TWS connection. Only the socket loop touches ib_async."""

import asyncio
import logging
import time
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from queue import Full, Queue
from threading import Event, Thread

from ib_async import IB, Stock

from . import config
from .accounts import redact_accounts, valid_account

# Library diagnostics contain raw accounts, executions and broker messages.
for namespace in ("ib_async", "eventkit"):
    logger = logging.getLogger(namespace)
    logger.addHandler(logging.NullHandler())
    logger.propagate = False


class BrokerError(Exception):
    """Safe operator feedback."""


class Mismatch(BrokerError):
    """Require an explicit new connection."""


MISMATCH = "Account mismatch. Check the profile and account, then select Connect."
UNAVAILABLE = "Check IB Gateway, sign in and complete MFA if prompted. Retrying automatically."
INCOMPLETE = "Incomplete IBKR snapshot. Values are unknown. Retrying."


def _number(value):
    try:
        amount = Decimal(str(value))
    except InvalidOperation:
        return None
    if not amount.is_finite() or abs(amount.adjusted()) > 100:
        return None
    return format(amount, "f")


def _owner(actual, expected):
    if actual != expected:
        raise Mismatch(MISMATCH)


def _balances(values, account, updated):
    fields = {}
    for row in values:
        _owner(row.account, account)
        if row.tag == "AccountReady" and row.value.lower() != "true":
            raise BrokerError(INCOMPLETE)
        fields[row.tag, row.currency] = _number(row.value)
    bases = [c for tag, c in fields if tag == "NetLiquidation" and c != "BASE"]
    if len(bases) != 1 or not bases[0]:
        raise BrokerError(INCOMPLETE)
    base = bases[0]
    net = fields["NetLiquidation", base]
    if net is None:
        raise BrokerError(INCOMPLETE)

    def rate(currency):
        at = updated.get(("ExchangeRate", currency), -float("inf"))
        return fields.get(("ExchangeRate", currency)) if time.monotonic() - at <= 240 else None

    cash = []
    for tag, currency in sorted(fields):
        if tag != "CashBalance" or currency in ("BASE", ""):
            continue
        cash.append({"currency": currency, "balance": fields[tag, currency], "fx_rate": rate(currency)})
    # A rate can be reported even when there is no cash in that currency.
    usd = Decimal(1) if base == "USD" else Decimal(rate("USD") or 0)
    aud = Decimal(1) if base == "AUD" else Decimal(rate("AUD") or 0)
    return {
        "usd_aud": str(usd / aud) if usd > 0 and aud > 0 else None,
        "currency": base,
        "net_liquidation": net,
        "available_funds": fields.get(("AvailableFunds", base)),
        "buying_power": fields.get(("BuyingPower", base)),
        "realized_pnl": fields.get(("RealizedPnL", "BASE")),
        "unrealized_pnl": fields.get(("UnrealizedPnL", "BASE")),
        "cash": cash,
    }


def _positions(rows, portfolio, account):
    marks = {}
    for item in portfolio:
        _owner(item.account, account)
        marks[item.contract.conId] = item
    seen = set()
    for row in rows:
        _owner(row.account, account)
        c = row.contract
        if not c.conId or c.conId in seen or _number(row.position) is None:
            raise BrokerError(INCOMPLETE)
        seen.add(c.conId)
        if not row.position:
            continue
        mark = marks.get(c.conId)
        yield {
            "symbol": c.symbol, "currency": c.currency,
            "quantity": _number(row.position), "avg_price": _number(row.avgCost),
            "market_price": _number(mark.marketPrice) if mark else None,
            "market_value": _number(mark.marketValue) if mark else None,
            "unrealized_pnl": _number(mark.unrealizedPNL) if mark else None,
        }


def _identity(row, contract):
    # TWS order IDs are client-local. Never confuse another client's ID with ours.
    own = row.clientId == config.CLIENT_ID and row.orderId > 0
    return {
        "order_id": str(row.orderId) if own else f"external-{row.permId}",
        "client_ref": redact_accounts(row.orderRef) if own else None,
        "conid": str(contract.conId), "symbol": contract.symbol, "currency": contract.currency,
    }


def _order(trade, account):
    o, status = trade.order, trade.orderStatus
    _owner(o.account, account)
    return {
        **_identity(o, trade.contract),
        "side": o.action, "type": o.orderType, "status": status.status,
        "quantity": _number(o.totalQuantity), "filled": _number(status.filled),
        "remaining": _number(status.remaining), "price": _number(o.lmtPrice),
        "stop_price": _number(o.auxPrice),
    }


def _fill(fill, account):
    e, fee = fill.execution, fill.commissionReport
    _owner(e.acctNumber, account)
    return {
        **_identity(e, fill.contract), "execution_id": e.execId,
        "side": {"BOT": "BUY", "SLD": "SELL"}.get(e.side, e.side),
        "quantity": _number(e.shares), "price": _number(e.price),
        "commission": _number(fee.commission) if fee.execId == e.execId else None,
        "time": e.time.astimezone(UTC).isoformat(),
    }


class Session:
    """A new instance per socket. Discard the whole instance on failure or Disconnect."""

    def __init__(self, account, epoch):
        self.account = account
        self.epoch = epoch
        self.ib = IB()
        # We already own account updates. Avoid the library's additional
        # account-summary subscription on a 1102 (data retained) event.
        self.ib.errorEvent -= self.ib._onError
        self.ib.RaiseRequestErrors = True
        self.ib.errorEvent += self._error
        self.ib.disconnectedEvent += self._lost
        self.ib.accountValueEvent += self._value
        self.ready = False
        self.down_since = None
        self.revision = 0
        self.download = True
        self.updated = {}
        self.downloaded_at = 0
        self.tickers = {}
        self.packets = Queue(maxsize=8192)
        self.changed = Event()

    def _value(self, value):
        self.updated[value.tag, value.currency] = time.monotonic()

    def _lost(self):
        self.ready = False
        self.revision += 1
        self.packets = Queue(maxsize=8192)
        self.changed.set()

    def _error(self, req_id, code, message, contract):
        if code in (2100, 1300):  # Account updates revoked or socket port changed.
            self._lost()
            self.ib.client.disconnect()
        elif code in (1100, 1101, 1102, 2110):
            self._lost()
            self.down_since = time.monotonic() if code in (1100, 2110) else None
            if code == 1101:
                self.download = True
                self.updated.clear()
                # ib_async reuses Ticker objects by contract. Retire old
                # request IDs and listeners before reissuing lost subscriptions.
                for ticker in self.tickers.values():
                    wrapper = self.ib.wrapper
                    old_id = wrapper.endTicker(ticker, "mktData")
                    wrapper.reqId2Ticker.pop(old_id, None)
                    ticker.updateEvent.clear()
                self.tickers.clear()

    def verify(self):
        if not self.ib.isConnected() or self.down_since is not None:
            raise BrokerError(UNAVAILABLE)
        _owner(self.ib.managedAccounts(), [self.account])

    async def connect(self):
        if not valid_account(self.account, config.PROFILE):
            raise Mismatch(MISMATCH)
        # Wait for nextValidId and managedAccounts before any financial requests.
        self.ib.wrapper.clientId = config.CLIENT_ID
        await self.ib.client.connectAsync(config.GATEWAY, config.GATEWAY_PORT, config.CLIENT_ID, 5)
        self.verify()

    async def snapshot(self):
        self.verify()
        revision = self.revision
        started = datetime.now(UTC)
        ib = self.ib
        await ib.reqCurrentTimeAsync()
        # Account fields can update much less frequently than the socket.
        # Periodically obtain a full download rather than ageing balances by heartbeat.
        if self.download or time.monotonic() - self.downloaded_at >= 210:
            if not self.download:
                ib.client.reqAccountUpdates(False, self.account)
            self.download = False
            self.updated.clear()
            ib.wrapper.accountValues.clear()
            await ib.reqAccountUpdatesAsync(self.account)
            self.downloaded_at = time.monotonic()
        positions = await ib.reqPositionsAsync()
        ib.client.cancelPositions()
        orders = await ib.reqAllOpenOrdersAsync()
        fills = await ib.reqExecutionsAsync()
        self.verify()
        if revision != self.revision or self.changed.is_set():
            raise BrokerError(INCOMPLETE)
        # Keep terminal callbacks for reconciliation after orders leave the open set.
        orders.extend(
            t for t in ib.trades()
            if t.isDone() and t.order.clientId == config.CLIENT_ID and t not in orders
        )
        fees = {f.execution.execId: f.commissionReport for f in ib.fills()}
        snapshot = {
            "account": "••••" + self.account[-4:], "profile": config.PROFILE,
            "synced_at": started.isoformat(),
            **_balances(ib.accountValues(), self.account, self.updated),
            "positions": list(_positions(positions, ib.portfolio(), self.account)),
            "orders": [_order(t, self.account) for t in orders],
            "fills": [
                _fill(f._replace(commissionReport=fees[f.execution.execId]), self.account)
                for f in fills
            ],
        }
        self.ready = True
        return snapshot

    async def subscribe(self, symbol, conid):
        self.verify()
        if not self.ready:
            raise BrokerError(UNAVAILABLE)
        if conid in self.tickers:
            return
        stock = Stock(symbol, "SMART", "USD", conId=int(conid))
        details = await self.ib.reqContractDetailsAsync(stock)
        if len(details) != 1:
            raise BrokerError("Check the IBKR contract mapping.")
        c = details[0].contract
        if (c.symbol, c.conId, c.secType, c.currency) != (symbol, int(conid), "STK", "USD"):
            raise BrokerError("IBKR contract and symbol disagree.")
        self.verify()
        if not self.ready:
            raise BrokerError(UNAVAILABLE)
        ticker = self.ib.reqMktData(stock)
        ticker.marketDataType = 0  # require an explicit real-time entitlement callback
        self.tickers[conid] = ticker

        def update(t):
            if not self.ready or self.tickers.get(conid) is not t:
                return
            fields = {1: "bid", 2: "ask", 4: "last", 8: "volume"}
            packet = {"conid": conid, "symbol": symbol, "at": t.time, "mode": t.marketDataType}
            for tick in t.ticks:
                if tick.tickType in fields:
                    packet[fields[tick.tickType]] = tick.size if tick.tickType == 8 else tick.price
                elif tick.tickType in (0, 3) and not tick.size:
                    packet["bid" if tick.tickType == 0 else "ask"] = None
                elif tick.tickType in (66, 67, 68, 74):
                    packet["mode"] = 3
            try:
                self.packets.put_nowait(packet)
            except Full:
                self._lost()
                self.ib.client.disconnect()

        ticker.updateEvent += update


class Gateway:
    """Serialize socket operations on one asyncio thread shared by worker loops."""

    def __init__(self):
        self.session = None
        self.loop = None
        self.thread = None

    def call(self, coroutine, timeout=15):
        if self.loop is None:
            self.loop = asyncio.new_event_loop()
            self.thread = Thread(target=self.loop.run_forever, daemon=True, name="tws")
            self.thread.start()
        task = asyncio.run_coroutine_threadsafe(coroutine, self.loop)
        try:
            return task.result(timeout)
        except TimeoutError:
            task.cancel()
            raise BrokerError(UNAVAILABLE) from None

    async def close(self):
        if self.session:
            old, self.session = self.session, None
            old._lost()
            old.ib.client.disconnect()

    async def observe(self, account, epoch):
        s = self.session
        if s and (s.epoch != epoch or s.account != account or not s.ib.isConnected()):
            await self.close()
            s = None
        if s and s.down_since is not None:
            if time.monotonic() - s.down_since > 30:
                await self.close()
            raise BrokerError("IBKR upstream disconnected. Waiting for recovery.")
        try:
            if not s:
                self.session = s = Session(account, epoch)
                await s.connect()
            if s.changed.is_set():
                raise BrokerError("IBKR interrupted. Rechecking the account.")
            return await asyncio.wait_for(s.snapshot(), timeout=9)
        except BrokerError:
            if not s.changed.is_set():
                await self.close()
            raise
        except BaseException:
            await self.close()
            raise


gateway = Gateway()
