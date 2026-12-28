"""Only the supervised paper writer may submit TWS orders."""

import asyncio
import os

from ib_async import LimitOrder, MarketOrder, Stock, StopOrder

from . import config
from .accounts import valid_account
from .broker import gateway
from .risk import number, require


def reference(intent_id, leg):
    return "at-" + intent_id.hex + "-" + leg


def check(account):
    require(
        config.PROFILE == "paper"
        and os.getenv("PAPER_EXECUTION") == "enabled"
        and valid_account(account, "paper"),
        "Paper session required.",
    )


async def send(session, account, epoch, order, kind):
    """Run inside the dispatch fence, with no suspension between bracket legs."""
    check(account)
    require(
        session is not None and session is gateway.session and session.ready
        and session.epoch == epoch and session.account == account,
        "Paper session changed. Reconcile first.",
    )
    session.verify()
    ib = session.ib
    candidate = order["candidate"]
    stock = Stock(order["symbol"], "SMART", "USD", conId=int(candidate["conid"]))

    def ref(leg):
        return reference(order["id"], leg)

    if kind in ("cancel_entry", "cancel_stop"):
        leg = kind.removeprefix("cancel_")
        identifier = order["legs"][leg]["id"]
        matches = [
            t for t in ib.openTrades()
            if t.order.account == account and t.order.clientId == config.CLIENT_ID
            and str(t.order.orderId) == identifier and t.order.orderRef == ref(leg)
            and t.contract.conId == stock.conId
        ]
        require(len(matches) == 1, "Cannot verify cancellation ownership.")
        trade = matches[0]
        ib.client.cancelOrder(trade.order.orderId, "")
        return {kind: trade}

    args = {"account": account, "tif": "DAY", "outsideRth": False}
    qty = order["quantity"]
    if kind == "entry":
        parent = LimitOrder(
            "BUY", qty, float(number(candidate["ask"])), **args,
            orderRef=ref("entry"), orderId=ib.client.getReqId(), transmit=False,
        )
        stop = StopOrder(
            "SELL", qty, float(number(candidate["stop"])), **args,
            orderRef=ref("stop"), orderId=ib.client.getReqId(), transmit=True,
            parentId=parent.orderId,
        )
        require(parent.orderId > 0, "Missing broker order ID.")
        return {"entry": ib.placeOrder(stock, parent), "stop": ib.placeOrder(stock, stop)}

    require(kind == "exit" and 0 < order["held"] <= qty, "Unsafe exit quantity.")
    exit_order = MarketOrder("SELL", order["held"], **args, orderRef=ref("exit"))
    return {"exit": ib.placeOrder(stock, exit_order)}


async def acknowledgement(session, trades):
    """A local Trade object alone proves nothing. Wait for broker status."""
    while session is gateway.session and session.ready:
        if all(
            t.orderStatus.status in (
                ("Cancelled", "ApiCancelled", "Filled") if leg.startswith("cancel_")
                else ("Submitted", "PreSubmitted", "Filled")
            )
            for leg, t in trades.items()
        ):
            return {
                leg: str(t.order.orderId) for leg, t in trades.items()
                if not leg.startswith("cancel_")
            }
        await asyncio.sleep(0.05)
    raise ConnectionError
