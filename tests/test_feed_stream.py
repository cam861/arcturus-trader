from datetime import UTC, datetime, timedelta

import pytest

from trader.broker import BrokerError
from trader.feed_stream import _number, _recent, realtime, stream, subscribe


def test_entitlement_and_quote_age_guard():
    assert realtime("RpB")
    for code in ["D", "Z", "Y", "N", "i", "Ri", "", None]:
        assert not realtime(code)
    now = datetime.now(UTC)
    assert _recent(now, now)
    assert not _recent(now, now - timedelta(seconds=6))
    assert not _recent(now, now + timedelta(seconds=2))
    assert not _recent(now, None)


def test_no_estimation_from_abbreviations_or_closing_prices():
    for value in ["C23", "1.28K", "1.0M", "NaN", "Infinity", None]:
        assert _number(value) is None
    assert _number("1,230") == 1230


def test_fixed_market_data_protocol():
    for malformed in ["", "0", "1+{}", "2/3", "-4", "5\n"]:
        with pytest.raises(BrokerError):
            subscribe(malformed)
    for url in ["wss://localhost", "http://localhost", "https://example.org"]:
        with pytest.raises(BrokerError):
            stream(url, None)
