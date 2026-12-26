"""Pure safety checks. No recorded responses or external accounts."""

import unittest

from trader.broker import BrokerError, _check_account, _Gateway


class GatewayPolicy(unittest.TestCase):
    def test_profile_and_exact_id_format(self):
        _check_account("DU1234567", "paper")
        _check_account("U1234567", "live")
        for account, profile in [
            ("U1234567", "paper"), ("DU1234567", "live"), ("U1234567", "unknown"),
            ("", "paper"), ("U1234567/..", "live"), ("U1234567\n", "live"),
        ]:
            with self.assertRaises(BrokerError) as error:
                _check_account(account, profile)
            self.assertNotIn("1234567", str(error.exception))

    def test_bad_config_rejected_before_connect(self):
        for url in [
            "http://localhost", "https://user:password@localhost", "https://example.org",
            "https://localhost?token=value", "https://localhost/orders", "https://[",
        ]:
            with self.assertRaises(BrokerError) as error:
                _Gateway(url, "DU1234567", None)
            self.assertNotIn(url, str(error.exception))
        for pin in ["::", "a" * 63, "g" * 64]:
            with self.assertRaises(BrokerError):
                _Gateway("https://127.0.0.1:5000", "DU1234567", pin)

    def test_transport_only_accepts_observation_routes(self):
        gateway = _Gateway("https://host.docker.internal:5000/v1/api", "DU1234567", "ab:" * 31 + "ab")
        self.assertEqual(gateway.pin, "ab" * 32)
        for key in ("place", "cancel", "modify", "logout", "iserver/account/orders"):
            with self.assertRaises(KeyError):
                gateway.read(key)
        with self.assertRaises(BrokerError):
            gateway.read("positions", "../orders")
