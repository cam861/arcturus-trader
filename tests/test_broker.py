"""Local safety checks. No recorded responses or external accounts."""

import socket
import unittest
from unittest.mock import patch

from trader.broker import (
    BrokerError,
    _check_account,
    _check_session,
    _Gateway,
    _label,
    _number,
    observe,
)


class GatewayPolicy(unittest.TestCase):
    def test_profile_and_exact_id_format(self):
        _check_account("DU1234567", "paper")
        _check_account("DUR123456", "paper")
        _check_account("U1234567", "live")
        for account, profile in [
            ("U1234567", "paper"),
            ("DU1234567", "live"),
            ("DUR123456", "live"),
            ("DURR123456", "paper"),
            ("U1234567", "unknown"),
            ("", "paper"),
            ("U1234567/..", "live"),
            ("U1234567\n", "live"),
        ]:
            with self.assertRaises(BrokerError) as error:
                _check_account(account, profile)
            self.assertNotIn("1234567", str(error.exception))

    def test_bad_config_rejected_before_connect(self):
        for url in [
            "http://localhost",
            "https://user:password@localhost",
            "https://example.org",
            "https://localhost?token=value",
            "https://localhost/orders",
            "https://[",
        ]:
            with self.assertRaises(BrokerError) as error:
                _Gateway(url, "DU1234567", None)
            self.assertNotIn(url, str(error.exception))
        for pin in ["::", "a" * 63, "g" * 64]:
            with self.assertRaises(BrokerError):
                _Gateway("https://127.0.0.1:5000", "DU1234567", pin)

    @patch("trader.broker.http.client.HTTPSConnection")
    def test_gateway_identifies_client_on_status_and_account_reads(self, connection):
        conn = connection.return_value
        response = conn.getresponse.return_value.__enter__.return_value
        response.status = 200
        response.read.return_value = b"{}"
        for route in ("status", "accounts"):
            gateway = _Gateway("https://localhost:5001", "DUR123456", None)
            gateway.read(route)
            headers = conn.request.call_args.kwargs["headers"]
            self.assertTrue(headers["User-Agent"].startswith("ArcturusTrader/"))

    def test_transport_only_accepts_observation_routes(self):
        gateway = _Gateway(
            "https://host.docker.internal:5000/v1/api", "DU1234567", "ab:" * 31 + "ab"
        )
        self.assertEqual(gateway.pin, "ab" * 32)
        for key in ("place", "cancel", "modify", "logout", "iserver/account/orders"):
            with self.assertRaises(KeyError):
                gateway.read(key)
        with self.assertRaises(BrokerError):
            gateway.read("positions", "../orders")


class ObservationSafety(unittest.TestCase):
    def test_unsafe_configuration_fails_before_io(self):
        for profile, account in [("PAPER", "U1234567"), ("LIVE", "DU1234567")]:
            with self.assertRaisesRegex(BrokerError, "Account mismatch"):
                observe("not a URL", account, profile)

    def test_session_requires_all_three_flags(self):
        _check_session(connected=True, authenticated=True, competing=False)
        for flag in [False, None, 1, "true"]:
            with self.assertRaisesRegex(BrokerError, "Sign in"):
                _check_session(connected=True, authenticated=flag, competing=False)
            with self.assertRaisesRegex(BrokerError, "Sign in"):
                _check_session(connected=flag, authenticated=True, competing=False)
        with self.assertRaisesRegex(BrokerError, "competing"):
            _check_session(connected=True, authenticated=True, competing=True)
        with self.assertRaises(BrokerError):
            _check_session(connected=True, authenticated=True)

    def test_unreachable_gateway_does_not_report_empty_portfolio(self):
        # Reserve a loopback port without listening, so a real connect fails locally.
        with socket.socket() as port:
            port.bind(("127.0.0.1", 0))
            url = f"https://127.0.0.1:{port.getsockname()[1]}"
            with self.assertRaisesRegex(BrokerError, "Cannot reach") as error:
                observe(url, "DU1234567", "paper")
            self.assertNotIn("DU1234567", str(error.exception))

    def test_decimal_precision_and_unknown_values(self):
        for invalid in [None, "", "infinity", "NaN", "N/A", 1.7976931348623157e308]:
            self.assertIsNone(_number(invalid))
        for valid in ["0", "0.00000001", "-123456789123456.99"]:
            self.assertEqual(_number(valid), valid)

    def test_account_id_redaction(self):
        self.assertNotIn("1234567", _label("DU1234567"))
        self.assertNotIn("1234567", _label("U1234567"))
        self.assertEqual(_label("Account DUR123456"), "Account ••••")
