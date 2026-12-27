from datetime import UTC, datetime
from decimal import Decimal as D

import pytest

from trader.risk import Capacity, PaperError, entry_window, number, size


def test_nonfinite_inputs_cannot_authorise():
    for value in [None, "", "nan", "inf", "1e35"]:
        with pytest.raises(PaperError):
            number(value)


def test_winner_never_replenishes_loss_limit():
    for amount in (5000, 5500):
        with pytest.raises(PaperError):
            size(Capacity(amount, 5000, 5000, 5000, day_loss=50), D(10), D(9), D("1.5"))


def test_smallest_budget_and_whole_shares():
    for price in range(2, 100):
        for fx in (D("1.1"), D("1.5")):
            result = size(Capacity(5000, 2000, 5000, 5000), D(price), D(price) - D(".01"), fx)
            assert D(result["risk_aud"]) <= D("12.50")
            assert result["quantity"] > 0
            assert D(result["gross_aud"]) == result["quantity"] * price * fx <= 2000
    for used in (
        dict(count=3),
        dict(gross=4999),
        dict(sector=2000),
        dict(risk=50),
        dict(week_loss=149),
        dict(day_loss=47),
    ):
        with pytest.raises(PaperError):
            size(Capacity(5000, 5000, 5000, 5000, **used), D(10), D(9), D("1.5"))


def test_exchange_entry_window_including_holiday_and_early_close():
    entry_window(datetime(2025, 11, 28, 14, 50, tzinfo=UTC))
    for day, hour, minute in [(27, 15, 0), (28, 14, 49), (28, 17, 30), (29, 15, 0)]:
        with pytest.raises(PaperError):
            entry_window(datetime(2025, 11, day, hour, minute, tzinfo=UTC))
