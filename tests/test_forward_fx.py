import asyncio
import time
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from ib_async import IB, Forex, Stock

from trader import config, strategy
from trader.forward_fx import ForwardFX


@pytest.fixture
def fx(monkeypatch):
    monkeypatch.setattr(config, "FORWARD", True)
    monkeypatch.setattr(config, "LIVE", False)
    ib = IB()
    details = [SimpleNamespace(contract=Forex("AUDUSD", conId=23))]
    ib.reqContractDetailsAsync = AsyncMock(return_value=details)
    ib.reqMktData = MagicMock(side_effect=lambda c: ib.wrapper.startTicker(27, c, "mktData"))
    return ForwardFX(ib)


def quote(fx, bid=0.6249, ask=0.6251, mode=1):
    wrapper = fx.ib.wrapper
    wrapper.tcpDataArrived()
    wrapper.marketDataType(27, mode)
    wrapper.priceSizeTick(27, 1, bid, 1000)
    wrapper.priceSizeTick(27, 2, ask, 1000)
    wrapper.tcpDataProcessed()


def result(fx):
    data = {"cash": [], "currency": "AUD", "usd_aud": None}
    asyncio.run(fx.supplement(data))
    return data


def test_real_wrapper_and_precedence(fx):
    assert result(fx)["usd_aud"] is None
    assert fx.ticker.marketDataType == 0
    contract = fx.ib.reqMktData.call_args.args[0]
    assert (
        contract.exchange,
        contract.secType,
        contract.symbol,
        contract.currency,
        contract.conId,
    ) == ("IDEALPRO", "CASH", "AUD", "USD", 23)
    quote(fx)
    data = result(fx)
    assert Decimal(strategy.fx_rate(data)) == Decimal("1.6")
    assert data["cash"] == [] and "simulation" in data["fx_source"]
    existing = {"usd_aud": "1.52"}
    asyncio.run(fx.supplement(existing))
    assert existing == {"usd_aud": "1.52"}
    assert fx.ib.reqMktData.call_count == 1


@pytest.mark.parametrize("mode", [0, 2, 3, 4])
def test_no_nonlive(fx, mode):
    result(fx)
    quote(fx, mode=mode)
    assert result(fx)["usd_aud"] is None


@pytest.mark.parametrize("bid,ask", [(0, 0.7), (0.7, 0.6), (0.6, 0.7), (float("nan"), 0.7)])
def test_no_bad_quote(fx, bid, ask):
    result(fx)
    quote(fx, bid, ask)
    assert result(fx)["usd_aud"] is None


def test_stale_or_lost(fx):
    result(fx)
    quote(fx)
    assert fx.rate()
    fx.times[1] = time.monotonic() - 26
    assert not fx.rate()
    quote(fx)
    fx.ticker.askSize = 0
    assert not fx.rate()
    quote(fx)
    fx.reset()
    assert not fx.rate()
    quote(fx)
    assert fx.rate()
    old = fx.ticker
    fx.reset(dropped=True)
    assert 27 not in fx.ib.wrapper.reqId2Ticker
    assert result(fx)["usd_aud"] is None
    fx.update(old)
    assert not fx.rate() and fx.ib.reqMktData.call_count == 2


def test_disabled(fx, monkeypatch):
    monkeypatch.setattr(config, "FORWARD", False)
    assert not result(fx)["usd_aud"]
    monkeypatch.setattr(config, "FORWARD", True)
    monkeypatch.setattr(config, "LIVE", True)
    assert not result(fx)["usd_aud"]
    fx.ib.reqContractDetailsAsync.assert_not_called()


def test_bad_contract(fx):
    fx.ib.reqContractDetailsAsync.return_value = [
        SimpleNamespace(contract=Stock("AUD", "SMART", "USD", conId=29))
    ]
    assert not result(fx)["usd_aud"]
    fx.ib.reqMktData.assert_not_called()


def test_no_duplicate_request_after_timeout(fx):
    fx.ib.reqContractDetailsAsync.side_effect = TimeoutError()
    for _ in range(2):
        assert not result(fx)["usd_aud"]
    assert fx.ib.reqContractDetailsAsync.call_count == 1
