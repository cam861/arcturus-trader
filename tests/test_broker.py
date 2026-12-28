"""Local safety checks. No recorded responses or external accounts."""

import json
import socket
import unittest
from unittest.mock import Mock, patch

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

    @patch("trader.broker.http.client.HTTPSConnection")
    def test_optional_fx_failure_does_not_hide_auth_failure(self, connection):
        conn = connection.return_value
        response = conn.getresponse.return_value.__enter__.return_value
        for status, body in [(503, b""), (200, b"invalid"), (200, b'{"error":"missing","rate":1}')]:
            response.status = status
            response.read.return_value = body
            self.assertEqual(_Gateway("https://localhost", "DU1234567", None).read("usd_aud"), {})
            self.assertEqual(
                conn.request.call_args.args,
                ("GET", "/v1/api/iserver/exchangerate?source=USD&target=AUD"),
            )
        response.status = 401
        with self.assertRaisesRegex(BrokerError, "Sign in"):
            _Gateway("https://localhost", "DU1234567", None).read("usd_aud")

    def test_transport_only_accepts_observation_routes(self):
        gateway = _Gateway(
            "https://host.docker.internal:5000/v1/api", "DU1234567", "ab:" * 31 + "ab"
        )
        self.assertEqual(gateway.pin, "ab" * 32)
        self.assertEqual(gateway.routes["usd_aud"], "iserver/exchangerate?source=USD&target=AUD")
        for key in ("place", "cancel", "modify", "logout", "initialize", "iserver/account/orders"):
            with self.assertRaises(KeyError):
                gateway.read(key)
        with self.assertRaises(BrokerError):
            gateway.read("positions", "../orders")


class ObservationSafety(unittest.TestCase):
    @patch("trader.broker.time.sleep")
    @patch("trader.broker.http.client.HTTPSConnection")
    def test_initial_401_rechecks_status_only_after_paper_account_match(self, connection, sleep):
        conn = connection.return_value
        status = "/v1/api/iserver/auth/status"
        portfolio = "/v1/api/portfolio/accounts"
        for profile, account, connect, code, expected, error in [
            ("paper", "DU1234567", True, 401, [status, portfolio, status], "not ready"),
            ("paper", "DU7654321", True, 401, [status, portfolio], "Account mismatch"),
            ("paper", "DU1234567", False, 401, [status], "Sign in"),
            ("live", "U1234567", True, 401, [status], "Sign in"),
            ("paper", "DU1234567", True, 403, [status], "Sign in"),
        ]:
            conn.request.reset_mock()
            accounts = Mock(status=200)
            accounts.read.return_value = b'[{"accountId":"DU1234567"}]'
            conn.getresponse.return_value.__enter__.side_effect = [
                Mock(status=code),
                accounts,
                Mock(status=401),
            ]
            with self.assertRaisesRegex(BrokerError, error):
                observe("https://localhost", account, profile, connect=connect)
            self.assertEqual([call.args[1] for call in conn.request.call_args_list], expected)

    @patch("trader.broker._Gateway")
    def test_fx_timeout_still_requires_final_account_and_session_checks(self, gateway):
        account = "DU1234567"
        active = {"authenticated": True, "connected": True, "competing": False}
        selected = {"accounts": [account], "selectedAccount": account}
        client = gateway.return_value
        client.deadline = float("inf")
        reads = [
            active,
            selected,
            [{"accountId": account, "currency": "AUD"}],
            {"netliquidation": {"amount": "100"}},
            {"BASE": {}},
            [],
            {"snapshot": True, "orders": []},
            [],
            TimeoutError(),
            selected,
        ]
        client.read.side_effect = [*reads, active]
        snapshot = observe("https://localhost", account, "paper")
        self.assertNotIn("usd_aud", snapshot)
        client.read.side_effect = [*reads, dict(active, competing=True)]
        with self.assertRaisesRegex(BrokerError, "competing"):
            observe("https://localhost", account, "paper")

    @patch("trader.broker._Gateway")
    def test_paper_connect_requires_complete_snapshot_after_initialization(self, gateway):
        account = "DU1234567"
        active = {"authenticated": True, "connected": True, "competing": False, "established": True}
        selected = {"accounts": [account], "selectedAccount": account}
        client = gateway.return_value
        client.deadline = float("inf")
        client.read.side_effect = [
            {"authenticated": False, "connected": True, "competing": False},
            [{"accountId": account, "currency": "AUD"}],
            active,
            selected,
            {"netliquidation": {"amount": "1200.45"}},
            {"BASE": {}},
            [],
            {"snapshot": True, "orders": []},
            [],
            {"rate": "1.53463682"},
            selected,
            active,
        ]
        snapshot = observe("https://localhost", account, "paper", connect=True)
        client.initialize.assert_called_once_with()
        self.assertEqual(snapshot["net_liquidation"], "1200.45")
        self.assertEqual(snapshot["currency"], "AUD")
        self.assertEqual(snapshot["usd_aud"], "1.53463682")
        self.assertEqual(snapshot["cash"], [])

    @patch("trader.broker.http.client.HTTPSConnection")
    def test_initialization_failure_reports_status_without_broker_details(self, connection):
        response = connection.return_value.getresponse.return_value.__enter__.return_value
        response.status = 503
        with self.assertRaisesRegex(BrokerError, "paper brokerage session .*503"):
            _Gateway("https://localhost", "DU1234567", None).initialize()
        response.read.assert_not_called()

    @patch("trader.broker.http.client.HTTPSConnection")
    def test_only_known_init_error_gets_specific_sso_guidance(self, connection):
        response = connection.return_value.getresponse.return_value.__enter__.return_value
        response.status = 500
        for body, expected in [
            (b'{"error":"failed to generate sso dh token"}', "paper sign-in token"),
            (b'{"error":"failed for DU1234567"}', "HTTP 500"),
            (b"DU1234567", "HTTP 500"),
        ]:
            response.read.return_value = body
            with self.assertRaisesRegex(BrokerError, expected) as error:
                _Gateway("https://localhost", "DU1234567", None).initialize()
            self.assertNotIn("DU1234567", str(error.exception))

    @patch("trader.broker.time.sleep")
    @patch("trader.broker.http.client.HTTPSConnection")
    def test_paper_connect_initializes_once_then_checks_selected_account(self, connection, sleep):
        conn = connection.return_value
        response = conn.getresponse.return_value.__enter__.return_value
        response.status = 200
        response.read.side_effect = [
            b'{"authenticated":false,"connected":false,"competing":false}',
            b'[{"accountId":"DU1234567"}]',
            b'{"competing":false}',
            b'{"authenticated":true,"connected":true,"competing":false,"established":true}',
            b'{"accounts":["DU1234567"],"selectedAccount":"DU7654321"}',
        ]
        with self.assertRaisesRegex(BrokerError, "Account mismatch"):
            observe("https://localhost", "DU1234567", "paper", connect=True)
        requests = conn.request.call_args_list
        self.assertEqual(len(requests), 5)
        self.assertEqual(requests[2].args[:2], ("POST", "/v1/api/iserver/auth/ssodh/init"))
        self.assertEqual(
            json.loads(requests[2].kwargs["body"]), {"publish": True, "compete": False}
        )
        sleep.assert_any_call(2)

    @patch("trader.broker._Gateway")
    def test_rejected_non_competing_session_does_not_retry_or_expose_broker_text(self, gateway):
        client = gateway.return_value
        inactive = {"authenticated": False, "connected": True, "competing": False}
        for failure, expected in [
            ("Force compete capability must be used together with compete flag", "compete=false"),
            ("Other failure for DU1234567", "not ready"),
        ]:
            client.reset_mock()
            client.read.side_effect = [
                inactive,
                [{"accountId": "DU1234567"}],
                dict(inactive, fail=failure),
            ]
            with self.assertRaisesRegex(BrokerError, expected) as error:
                observe("https://localhost", "DU1234567", "paper", connect=True)
            self.assertNotIn(failure, str(error.exception))
            client.initialize.assert_called_once_with()

    @patch("trader.broker._Gateway")
    def test_no_initialization_on_monitor_live_competition_or_wrong_account(self, gateway):
        inactive = {"authenticated": False, "connected": False, "competing": False}
        for profile, account, connect, status in [
            ("paper", "DU1234567", False, inactive),
            ("live", "U1234567", True, inactive),
            ("paper", "DU1234567", True, dict(inactive, competing=True)),
            ("paper", "DU1234567", True, dict(inactive, competing=None)),
            ("paper", "DU1234567", True, inactive),
        ]:
            gateway.return_value.read.side_effect = [status, [{"accountId": "DU7654321"}]]
            with self.assertRaises(BrokerError):
                observe("https://localhost", account, profile, connect=connect)
            gateway.return_value.initialize.assert_not_called()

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
        with self.assertRaisesRegex(BrokerError, "not ready"):
            _check_session(connected=True, authenticated=True, competing=False, established=False)

    def test_unreachable_gateway_does_not_report_empty_portfolio(self):
        # A bound, non-listening port can refuse or time out depending on the OS.
        with socket.socket() as port:
            port.bind(("127.0.0.1", 0))
            url = f"https://127.0.0.1:{port.getsockname()[1]}"
            with self.assertRaisesRegex(BrokerError, "Cannot reach|gateway timed out") as error:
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
