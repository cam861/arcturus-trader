from datetime import UTC, datetime, timedelta

import pytest

from trader.broker import BrokerError
from trader.feed_stream import _number, _recent, realtime, stream, subscribe


def test_entitlement_and_quote_age_guard():
    assert realtime("RpB")
    for code in ["D", "Z", "Y", "N", "i", "Ri", "RD", "RZ", "Runknown", "", None]:
        assert not realtime(code)
    now = datetime.now(UTC)
    assert _recent(now, now)
    assert not _recent(now, now - timedelta(seconds=6))
    assert not _recent(now, now + timedelta(seconds=2))
    assert not _recent(now, None)


def test_no_estimation_from_abbreviations_or_closing_prices():
    for value in ["C23", "1.28K", "1.0M", "1,,2", "NaN", "Infinity", None]:
        assert _number(value) is None
    assert _number("1,230") == 1230


def test_fixed_market_data_protocol():
    for malformed in ["", "0", "1+{}", "2/3", "-4", "5\n"]:
        with pytest.raises(BrokerError):
            subscribe(malformed)
    for url in ["wss://localhost", "http://localhost", "https://example.org"]:
        with pytest.raises(BrokerError):
            stream(url, None)


def test_local_wss_verifies_actual_peer_before_upgrade():
    """Use ephemeral loopback TLS only. No brokerage server or market messages."""
    import hashlib
    import shutil
    import ssl
    import subprocess
    from pathlib import Path
    from tempfile import TemporaryDirectory
    from threading import Thread

    from websockets.sync.server import serve

    tool = shutil.which("openssl")
    if tool is None:
        pytest.skip("OpenSSL CLI required for an ephemeral test certificate")
    with TemporaryDirectory() as temp:
        cert, key = Path(temp) / "cert.pem", Path(temp) / "key.pem"
        subprocess.run(
            [
                tool,
                "req",
                "-x509",
                "-newkey",
                "rsa:2048",
                "-nodes",
                "-subj",
                "/CN=localhost",
                "-days",
                "1",
                "-keyout",
                str(key),
                "-out",
                str(cert),
            ],
            check=True,
            capture_output=True,
        )
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(cert, key)
        fingerprint = hashlib.sha256(ssl.PEM_cert_to_DER_cert(cert.read_text())).hexdigest()
        upgrades = []

        def track_peer(ws):
            upgrades.append(ws.request.path)
            ws.recv(timeout=2)

        with serve(track_peer, "127.0.0.1", 0, ssl=context) as server:
            thread = Thread(target=server.serve_forever, daemon=True)
            thread.start()
            url = f"https://127.0.0.1:{server.socket.getsockname()[1]}/v1/api"
            try:
                with stream(url, fingerprint) as active:
                    assert active.request.path == "/v1/api/ws"
                    active.send("tic")
                with pytest.raises(ssl.SSLError):
                    stream(url, "0" * 64)
                assert upgrades == ["/v1/api/ws"]
            finally:
                server.shutdown()
                thread.join(timeout=2)


def test_contract_mapping_is_unique_and_capped():
    from trader.feed import _contracts

    assert _contracts("") == {}
    for invalid in ("A:1,B:1", "A:1,A:2", "A:3+4", "../:1", "A:0", "SPY"):
        with pytest.raises(ValueError):
            _contracts(invalid)
    lines = [f"S{i}:{i}" for i in range(1, 87)]
    assert len(_contracts(",".join(lines[:85]))) == 85
    with pytest.raises(ValueError):
        _contracts(",".join(lines))
