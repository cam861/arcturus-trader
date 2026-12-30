"""Check the account subscription lifetime without connecting to TWS."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from trader import broker, config


def make_session(monkeypatch, forward):
    monkeypatch.setattr(config, "FORWARD", forward)
    s = broker.Session("DU1234567", 1)
    s.ib = ib = MagicMock()
    ib.managedAccounts.return_value = [s.account]
    ib.isConnected.return_value = True
    ib.accountValues.return_value = [
        SimpleNamespace(tag="NetLiquidation", value="100", currency="AUD", account=s.account)
    ]
    ib.reqCurrentTimeAsync = AsyncMock()
    ib.reqAccountUpdatesAsync = AsyncMock()
    ib.reqPositionsAsync = AsyncMock(return_value=[])
    ib.reqExecutionsAsync = AsyncMock(return_value=[])
    ib.reqAllOpenOrdersAsync = AsyncMock(return_value=[])
    s.forward_fx.supplement = AsyncMock()
    return s


def test_forward_keeps_one_account_stream(monkeypatch):
    s = make_session(monkeypatch, True)
    ib = s.ib
    for _ in range(4):
        s.downloaded_at -= 240
        assert asyncio.run(s.snapshot())["currency"] == "AUD"
    ib.reqAccountUpdatesAsync.assert_awaited_once_with(s.account)
    ib.client.reqAccountUpdates.assert_not_called()
    assert ib.reqCurrentTimeAsync.await_count == 4
    assert ib.reqPositionsAsync.await_count == ib.reqAllOpenOrdersAsync.await_count == 4
    assert ib.reqExecutionsAsync.await_count == s.forward_fx.supplement.await_count == 4
    s._error(-1, 1102, "", None)
    s.changed.clear()
    asyncio.run(s.snapshot())
    assert ib.reqAccountUpdatesAsync.await_count == 1
    s._error(-1, 1101, "", None)
    s.changed.clear()
    asyncio.run(s.snapshot())
    assert ib.reqAccountUpdatesAsync.await_count == 2


def test_nonforward_still_renews(monkeypatch):
    s = make_session(monkeypatch, False)
    asyncio.run(s.snapshot())
    s.downloaded_at -= 240
    asyncio.run(s.snapshot())
    s.ib.client.reqAccountUpdates.assert_called_once_with(False, s.account)
    assert s.ib.reqAccountUpdatesAsync.await_count == 2
    s.forward_fx.supplement.assert_not_called()


def test_stale_account_fx_does_not_become_current(monkeypatch):
    s = make_session(monkeypatch, True)
    s.ib.accountValues.return_value.append(
        SimpleNamespace(tag="ExchangeRate", currency="USD", value="1.5", account=s.account)
    )
    asyncio.run(s.snapshot())
    s.updated["ExchangeRate", "USD"] = broker.time.monotonic() - 260
    assert asyncio.run(s.snapshot())["usd_aud"] is None
    s.ib.managedAccounts.return_value = ["DU7654321"]
    with pytest.raises(broker.Mismatch):
        asyncio.run(s.snapshot())
