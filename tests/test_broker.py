"""Loopback TWS protocol tests. No broker credentials or external network."""

import asyncio
import struct
import time
import unittest
from unittest.mock import AsyncMock, patch

from ib_async import AccountValue, ContractDetails, Stock, Ticker
from ib_async.objects import TickData

from trader import broker, config

ACCOUNT = "DU1234567"


def frame(*fields):
    data = ("\0".join(map(str, fields)) + "\0").encode()
    return struct.pack(">I", len(data)) + data


async def receive(reader):
    size, = struct.unpack(">I", await reader.readexactly(4))
    return (await reader.readexactly(size)).decode().rstrip("\0").split("\0")


class SocketTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.owner = ACCOUNT
        self.complete = True
        self.handshake = True
        self.sockets = []
        self.requests = []
        self.gateway = broker.Gateway()
        self.server = await asyncio.start_server(self.serve, "127.0.0.1", 0)
        self.enterContext(patch.object(config, "GATEWAY", "127.0.0.1"))
        self.enterContext(patch.object(config, "GATEWAY_PORT", self.server.sockets[0].getsockname()[1]))

    async def asyncTearDown(self):
        await self.gateway.close()
        self.server.close()
        for writer in self.sockets:
            writer.close()
            await writer.wait_closed()
        await self.server.wait_closed()

    async def serve(self, reader, writer):
        self.sockets.append(writer)
        try:
            self.assertEqual(await reader.readexactly(4), b"API\0")
            await receive(reader)
            writer.write(frame(178, "20261228 12:00:00 UTC"))
            while True:
                fields = await receive(reader)
                kind = int(fields[0])
                self.requests.append(kind)
                if kind == 71 and self.handshake:
                    writer.write(frame(9, 1, 100) + frame(15, 1, self.owner))
                elif kind == 49:
                    writer.write(frame(49, 1, int(time.time())))
                elif kind == 6:
                    writer.write(frame(6, 2, "NetLiquidation", "100.25", "AUD", ACCOUNT))
                    writer.write(frame(6, 2, "ExchangeRate", "1.53", "USD", ACCOUNT))
                    writer.write(frame(6, 2, "CashBalance", "0", "USD", ACCOUNT))
                    writer.write(frame(54, 1, ACCOUNT))
                elif kind == 61 and self.complete:
                    writer.write(frame(62, 1))
                elif kind == 16:
                    writer.write(frame(53, 1))
                elif kind == 7:
                    writer.write(frame(55, 1, fields[2]))
                await writer.drain()
        except (asyncio.IncompleteReadError, ConnectionError):
            pass

    async def observe(self):
        return await asyncio.wait_for(self.gateway.observe(ACCOUNT, 1), 1)

    async def test_single_read_only_session_and_disconnect(self):
        result = await self.observe()
        self.assertNotIn(ACCOUNT, str(result))
        self.assertEqual(result["net_liquidation"], "100.25")
        self.assertIsNone(result["buying_power"])
        self.assertEqual(result["cash"][0]["fx_rate"], "1.53")
        self.assertEqual(result["positions"], [])
        await self.observe()
        self.assertEqual(len(self.sockets), 1)
        self.assertEqual(self.requests, [71, 49, 6, 61, 64, 16, 7, 49, 61, 64, 16, 7])
        await self.gateway.close()
        self.assertIsNone(self.gateway.session)

    async def test_worker_thread_and_new_epoch(self):
        gw = self.gateway
        try:
            for epoch in (1, 2):
                snapshot = await asyncio.to_thread(gw.call, gw.observe(ACCOUNT, epoch))
                self.assertEqual(snapshot["account"], "••••4567")
            self.assertEqual(len(self.sockets), 2)
        finally:
            await asyncio.to_thread(gw.call, gw.close())
            gw.loop.call_soon_threadsafe(gw.loop.stop)
            gw.thread.join(timeout=1)
            gw.loop.close()

    async def test_wrong_or_ambiguous_account_stops_before_reads(self):
        for owner in ("U1234567", "DU7654321", ACCOUNT + ",DU7654321"):
            self.owner = owner
            with self.assertRaises(broker.Mismatch):
                await self.observe()
            self.assertIsNone(self.gateway.session)
        self.assertEqual(self.requests, [71] * 3)

    async def test_timeout_never_proves_empty(self):
        for self.handshake in (False, True):
            self.complete = False
            with self.assertRaises(TimeoutError):
                await asyncio.wait_for(self.observe(), 0.2)
            self.assertIsNone(self.gateway.session)

    async def test_reconnect_and_ignore_old_callbacks(self):
        await self.observe()
        old = self.gateway.session
        self.sockets[0].close()
        await self.sockets[0].wait_closed()
        await asyncio.wait_for(asyncio.to_thread(old.changed.wait, 1), 2)
        await self.observe()
        old._lost()
        self.assertTrue(self.gateway.session.ready)
        self.assertEqual(len(self.sockets), 2)

    async def test_retained_and_lost_subscriptions(self):
        await self.observe()
        session = self.gateway.session
        stock = Stock("SPY", "SMART", "USD", conId=123)
        session.tickers["123"] = Ticker(contract=stock)
        session.ib.errorEvent.emit(-1, 1100, "", None)
        self.assertFalse(session.ready)
        with self.assertRaises(broker.BrokerError):
            await self.observe()
        session.changed.clear()
        session.ib.errorEvent.emit(-1, 1102, "", None)
        session.changed.clear()
        await self.observe()
        await session.subscribe("SPY", "123")
        self.assertIn("123", session.tickers)
        session.ib.errorEvent.emit(-1, 1101, "", None)
        self.assertFalse(session.tickers)
        session.changed.clear()
        await self.observe()
        self.assertEqual(len(self.sockets), 1)
        self.assertEqual(self.requests.count(6), 2)

    async def test_archive_during_retained_recovery_and_restore(self):
        await self.observe()
        s = self.gateway.session
        stock = Stock("SPY", "SMART", "USD", conId=123)
        s.ib.reqContractDetailsAsync = AsyncMock(return_value=[ContractDetails(contract=stock)])
        await s.subscribe("SPY", "123")
        original = s.tickers["123"]
        s._error(-1, 1100, "", None)
        s._error(-1, 1102, "", None)
        s.changed.clear()
        await self.observe()
        self.assertEqual(await s.retain({"SPY": "123"}), {"123"})
        original.updateEvent.emit(original)
        queued = s.packets.get_nowait()
        self.assertEqual(await s.retain({}), set())
        self.assertFalse(s.ib.wrapper.reqId2Ticker)
        await s.subscribe("SPY", "123")
        self.assertIsNot(original, s.tickers["123"])
        self.assertIsNot(queued["subscription"], s.subscriptions["123"])
        original.updateEvent.emit(original)
        self.assertTrue(s.packets.empty())
        await self.observe()
        self.assertEqual([r for r in self.requests if r in (1, 2)], [1, 2, 1])
        self.assertEqual(len(self.sockets), 1)

    async def test_price_callback_rejects_old_ticker(self):
        await self.observe()
        s = self.gateway.session
        stock = Stock("SPY", "SMART", "USD", conId=123)
        with patch.object(s.ib, "reqContractDetailsAsync", return_value=asyncio.sleep(
            0, result=[ContractDetails(contract=stock)]
        )):
            await s.subscribe("SPY", "123")
        ticker = s.tickers["123"]
        ticker.marketDataType = 1
        ticker.ticks = [TickData(None, 1, 123.4, 1)]
        ticker.updateEvent.emit(ticker)
        self.assertEqual(s.packets.get_nowait()["bid"], 123.4)
        s._error(-1, 1101, "", None)
        ticker.updateEvent.emit(ticker)
        self.assertTrue(s.packets.empty())
        s.changed.clear()
        await self.observe()
        with patch.object(s.ib, "reqContractDetailsAsync", return_value=asyncio.sleep(
            0, result=[ContractDetails(contract=stock)]
        )):
            await s.subscribe("SPY", "123")
        replacement = s.tickers["123"]
        replacement.updateEvent.emit(replacement)
        self.assertEqual(s.packets.qsize(), 1)


class Values(unittest.TestCase):
    def test_invalid_numbers(self):
        for value in (None, "", "infinity", "NaN", "N/A", 1.7976931348623157e308):
            self.assertIsNone(broker._number(value))
        self.assertEqual(broker._number("-123456789123456.99"), "-123456789123456.99")

    def test_broker_reports_account_not_ready(self):
        rows = [
            AccountValue(ACCOUNT, "NetLiquidation", "5", "AUD", ""),
            AccountValue(ACCOUNT, "AccountReady", "false", "", ""),
        ]
        with self.assertRaises(broker.BrokerError):
            broker._balances(rows, ACCOUNT, {})

    def test_conversion_without_cash_holding(self):
        rows = [
            AccountValue(ACCOUNT, "NetLiquidation", "5", "USD", ""),
            AccountValue(ACCOUNT, "ExchangeRate", "0.625", "AUD", ""),
        ]
        result = broker._balances(rows, ACCOUNT, {("ExchangeRate", "AUD"): time.monotonic()})
        self.assertEqual(result["usd_aud"], "1.6")
        self.assertEqual(result["cash"], [])

    def test_stale_fx_and_missing_net(self):
        rows = [
            AccountValue(ACCOUNT, "CashBalance", "5", "USD", ""),
            AccountValue(ACCOUNT, "ExchangeRate", "1.5", "USD", ""),
        ]
        with self.assertRaises(broker.BrokerError):
            broker._balances(rows, ACCOUNT, {})
        rows.append(AccountValue(ACCOUNT, "NetLiquidation", "5", "AUD", ""))
        self.assertIsNone(broker._balances(rows, ACCOUNT, {})["cash"][0]["fx_rate"])
