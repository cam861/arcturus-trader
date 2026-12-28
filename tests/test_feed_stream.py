from datetime import UTC, datetime, timedelta
from decimal import Decimal
from unittest import TestCase

from trader.broker import BrokerError
from trader.feed_stream import Book, _number


class FeedTest(TestCase):
    def setUp(self):
        self.book = Book("SPY", "1", 1)
        self.now = datetime.now(UTC).replace(second=0, microsecond=0)
        self.tick = {"symbol": "SPY", "conid": "1", "at": self.now, "mode": 1}
        self.window = (self.now, self.now + timedelta(hours=1))

    def test_sampled_volume_and_sparse_quote(self):
        self.book.update(dict(self.tick, bid=10, last=11, ask=12, volume=100), self.now, self.window)
        later = self.now + timedelta(seconds=2)
        self.book.update(dict(self.tick, at=later, last=12, volume=110), later, self.window)
        self.assertEqual(self.book.quote()["at"], self.now.isoformat())
        self.assertEqual(self.book.current.volume, Decimal(10))
        self.assertEqual(self.book.current.value, Decimal(120))

    def test_delayed_frozen_stale_or_unknown_mode_clears_prices(self):
        for mode in (0, 2, 3, 4):
            self.book.update(dict(self.tick, bid=10, last=11, ask=12), self.now, None)
            self.book.update(dict(self.tick, mode=mode), self.now, None)
            self.assertFalse(self.book.quote()["realtime"])
            self.assertIsNone(self.book.quote()["bid"])
        self.book.update(dict(self.tick, bid=1), self.now + timedelta(seconds=6), None)
        self.assertIsNone(self.book.quote()["bid"])

    def test_wrong_contract(self):
        with self.assertRaises(BrokerError):
            self.book.update(dict(self.tick, symbol="QQQ"), self.now, None)

    def test_no_estimation(self):
        for value in ["C23", "1.28K", "1.0M", "1,,2", "NaN", "Infinity", None]:
            self.assertIsNone(_number(value))
