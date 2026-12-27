"""Policy invariants independent of any broker transport or recorded responses."""

from datetime import UTC, datetime, timedelta
from itertools import product
from uuid import uuid4

import pytest

from trader import paper, paper_wire
from trader.risk import PaperError, check_quote


def test_partial_fill_and_late_exit_policy():
    for qty in range(1, 50):
        # A gap immediately inhibits the unfilled part of a Buy.
        for status in ("Submitted", "PendingCancel", "Inactive"):
            assert (
                paper._followup(
                    "gap", status, "Submitted", qty, halted=True, flattening=False, exit_seen=False
                )
                == "cancel_entry"
            )
        # A late fill after cancellation is protected or unwound, never ignored.
        assert (
            paper._followup(
                "protected",
                "Cancelled",
                "Submitted",
                qty,
                halted=True,
                flattening=False,
                exit_seen=False,
            )
            is None
        )
        assert (
            paper._followup(
                "gap", "Cancelled", "Submitted", qty, halted=True, flattening=False, exit_seen=False
            )
            == "cancel_stop"
        )
        assert (
            paper._followup(
                "exiting",
                "Cancelled",
                "Cancelled",
                qty,
                halted=True,
                flattening=False,
                exit_seen=False,
            )
            == "exit"
        )


def test_selling_requires_terminal_bracket_and_no_earlier_exit():
    states = (None, "PendingCancel", "PreSubmitted", "Submitted", "Filled", "Cancelled", "Inactive")
    for parent, child, qty, prior in product(states, states, (0, 1), (True, False)):
        result = paper._followup(
            "protected", parent, child, qty, halted=True, flattening=True, exit_seen=prior
        )
        if result == "exit":
            assert parent in ("Cancelled", "Filled") and child in ("Cancelled", "Filled")
            assert qty > 0 and not prior
        if prior:
            assert result is None
        for status in ("dispatching", "unresolved"):
            assert paper._followup(
                status, parent, child, qty, halted=True, flattening=True, exit_seen=prior
            ) not in ("entry", "exit", "cancel_stop")


def test_wire_never_builds_a_live_mutation():
    for action in ("entry", "cancel_entry", "cancel_stop", "exit"):
        for account in ("", "U1234567", "DU1234567/order", "DUR1234567?x"):
            with pytest.raises(PaperError):
                paper_wire.request(account, {}, action)


def test_durable_references():
    for _ in range(50):
        intent = uuid4()
        refs = {paper_wire.reference(intent, leg) for leg in ("entry", "stop", "exit")}
        assert len(refs) == 3 and paper_wire.reference(intent, "entry") in refs


def test_stale_future_or_expired_quotes_fail_before_sizing():
    now = datetime.now(UTC)
    for age, ttl in ((-1, 1), (2.001, 1), (0, 0), (0, -1)):
        with pytest.raises(PaperError, match="stale|expired"):
            check_quote(
                {
                    "quoted_at": (now - timedelta(seconds=age)).isoformat(),
                    "expires_at": (now + timedelta(seconds=ttl)).isoformat(),
                },
                now,
            )
