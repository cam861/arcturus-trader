import os
from unittest import IsolatedAsyncioTestCase
from unittest.mock import Mock, patch
from uuid import uuid4

from trader import broker, config, paper_wire
from trader.risk import PaperError


class OrderTest(IsolatedAsyncioTestCase):
    def setUp(self):
        self.session = broker.Session("DU1234567", 1)
        self.session.ready = True
        self.ib = self.session.ib
        self.ib.isConnected = Mock(return_value=True)
        self.ib.managedAccounts = Mock(return_value=[self.session.account])
        self.ib.client.getReqId = Mock(side_effect=[10, 11])
        self.ib.client.placeOrder = Mock()
        self.ib.client.cancelOrder = Mock()
        self.order = {
            "id": uuid4(), "symbol": "SPY", "quantity": 5, "held": 2,
            "candidate": {"conid": 123, "ask": "100", "stop": "99"},
            "legs": {"entry": {"id": "10"}},
        }
        self.enterContext(patch.object(broker.gateway, "session", self.session))

    def send(self, kind):
        return paper_wire.send(self.session, self.session.account, 1, self.order, kind)

    async def test_read_only_live_and_interrupted_sessions_never_write(self):
        with patch.dict(os.environ, PAPER_EXECUTION="disabled"):
            with self.assertRaises(PaperError):
                await self.send("entry")
        with patch.dict(os.environ, PAPER_EXECUTION="enabled"):
            with patch.object(config, "PROFILE", "live"), self.assertRaises(PaperError):
                await self.send("entry")
            self.session._lost()
            with self.assertRaises(PaperError):
                await self.send("exit")
        self.ib.client.placeOrder.assert_not_called()

    async def test_parent_stop_and_owned_cancel(self):
        with patch.dict(os.environ, PAPER_EXECUTION="enabled"):
            trades = await self.send("entry")
            parent, child = trades["entry"].order, trades["stop"].order
            self.assertFalse(parent.transmit)
            self.assertTrue(child.transmit)
            self.assertEqual(child.parentId, parent.orderId)
            self.assertEqual(child.auxPrice, 99)
            self.assertEqual(parent.totalQuantity, child.totalQuantity)
            parent.clientId = 99
            with self.assertRaises(PaperError):
                await self.send("cancel_entry")
            self.ib.client.cancelOrder.assert_not_called()
            parent.clientId = config.CLIENT_ID
            await self.send("cancel_entry")
            self.ib.client.cancelOrder.assert_called_once_with(10, "")
