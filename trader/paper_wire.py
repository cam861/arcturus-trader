"""Client Portal wire format for the isolated paper supervisor."""

import hashlib
import json
import os
import re
from contextlib import contextmanager
from http.client import HTTPSConnection

from . import broker, config
from .accounts import valid_account
from .risk import number, require


def reference(intent_id, leg):
    return "at-" + intent_id.hex + "-" + leg


@contextmanager
def prepare(account):
    """Verify the signed-in session and authenticate the actual socket before dispatch."""
    require(
        config.PROFILE == "paper"
        and os.getenv("PAPER_EXECUTION") == "enabled"
        and valid_account(account, "paper"),
        "Paper session required.",
    )
    gateway = broker._Gateway(config.GATEWAY, account, config.PIN)
    broker._check_session(**gateway.read("status"))
    broker._check_selected(gateway.read("accounts"), account)
    wire = HTTPSConnection(gateway.host, gateway.port, context=gateway.context, timeout=3)
    try:
        wire.connect()
        if gateway.pin:
            cert = wire.sock.getpeercert(binary_form=True)
            require(hashlib.sha256(cert).hexdigest() == gateway.pin, "IBKR certificate mismatch.")
        # Bound the actual write while Stop is serialized with it. Read the result later.
        wire.sock.settimeout(0.5)
        yield wire
    finally:
        wire.close()


def request(account, order, kind):
    require(
        config.PROFILE == "paper"
        and os.getenv("PAPER_EXECUTION") == "enabled"
        and valid_account(account, "paper"),
        "Paper session required.",
    )
    base = f"/v1/api/iserver/account/{account}"
    if kind in ("cancel_entry", "cancel_stop"):
        identifier = order["legs"][kind.removeprefix("cancel_")]["id"]
        require(re.fullmatch(r"[0-9]+", identifier), "Invalid broker order identifier.")
        return "DELETE", f"{base}/order/{identifier}", None
    candidate = order["candidate"]
    common = {
        "acctId": account,
        "conid": int(candidate["conid"]),
        "ticker": order["symbol"],
        "tif": "DAY",
        "outsideRTH": False,
        "quantity": order["quantity"],
    }
    if kind == "entry":
        parent = reference(order["id"], "entry")
        orders = [
            {
                **common,
                "cOID": parent,
                "side": "BUY",
                "orderType": "LMT",
                "price": float(number(candidate["ask"])),
            },
            {
                **common,
                "cOID": reference(order["id"], "stop"),
                "parentId": parent,
                "side": "SELL",
                "orderType": "STP",
                "price": float(number(candidate["stop"])),
            },
        ]
    else:
        require(kind == "exit" and 0 < order["held"] <= order["quantity"], "Unsafe exit quantity.")
        orders = [
            {
                **common,
                "cOID": reference(order["id"], "exit"),
                "quantity": order["held"],
                "side": "SELL",
                "orderType": "MKT",
            }
        ]
    return "POST", f"{base}/orders", json.dumps({"orders": orders}, allow_nan=False)


def acknowledgement(wire, order, kind):
    """Never auto-confirm IBKR warnings. Acknowledgement is not reconciliation."""
    wire.sock.settimeout(4)
    with wire.getresponse() as response:
        require(response.status == 200, "Broker response needs review.")
        body = json.loads(response.read(65536))
    if kind.startswith("cancel_"):
        require(isinstance(body, dict) and not body.get("error"), "Cancellation unconfirmed.")
        return {}
    require(isinstance(body, list) and body, "Missing broker acknowledgement.")
    ids = {}
    for result in body:
        require(
            not result.get("message")
            and not result.get("error")
            and re.fullmatch(r"[0-9]+", str(result.get("order_id"))),
            "IBKR requires review. No warning confirmed.",
        )
        for leg in ("entry", "stop") if kind == "entry" else ("exit",):
            if result.get("local_order_id") == reference(order["id"], leg):
                ids[leg] = str(result["order_id"])
    return ids
