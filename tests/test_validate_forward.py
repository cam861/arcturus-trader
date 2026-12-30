import json
from types import SimpleNamespace

import pytest

from ops import validate_forward as verify
from trader import config, forward_status


def test_missing_mount_stops_before_docker(tmp_path, monkeypatch):
    monkeypatch.setattr(verify, "DRIVE", tmp_path)
    monkeypatch.setattr(verify, "run", lambda *_: pytest.fail("No services expected"))
    with pytest.raises(SystemExit, match="mounted"):
        verify.topology()


@pytest.mark.parametrize(
    "key,value",
    [
        ("PAPER_EXECUTION", "enabled"),
        ("PAPER_REVIEWED_MAPPING", "approved"),
        ("FORWARD_RECOVERY", "disabled"),
    ],
)
def test_verify_rejects_unsafe_settings_before_db(monkeypatch, key, value):
    monkeypatch.setattr(config, "FORWARD", True)
    monkeypatch.setenv("PAPER_EXECUTION", "disabled")
    monkeypatch.setenv("PAPER_REVIEWED_MAPPING", "")
    monkeypatch.setenv("FORWARD_RECOVERY", "enabled")
    monkeypatch.setenv(key, value)
    monkeypatch.setattr(forward_status.db, "connect", lambda: pytest.fail("No connection expected"))
    with pytest.raises(ValueError):
        forward_status.check("worker")


def test_combined_read_only_sequence_with_pending_qualification(monkeypatch, capsys):
    monkeypatch.setattr("sys.argv", ["validate_forward.py"])
    monkeypatch.setattr(verify, "topology", lambda: {"worker": "w", "web": "ui"})
    calls = []

    def run(*args, **kwargs):
        calls.append(args)
        if args[0] == "curl":
            return SimpleNamespace(returncode=0, stdout='{"ready":true}')
        if args[0] == "node":
            return SimpleNamespace(returncode=0)
        assert args[:2] == ("docker", "exec") and args[3:5] == ("python", "-m")
        result = {"ready": True, "mapping": "frozen"}
        if args[5] == "trader.forward_status":
            result["source"] = {
                str(p.relative_to(verify.ROOT)): verify.sha256(p.read_bytes()).hexdigest()
                for p in [
                    *(verify.ROOT / "trader").glob("*.py"),
                    verify.ROOT / "pyproject.toml",
                    verify.ROOT / "uv.lock",
                ]
            }
        if args[5] == "trader.qualification_check":
            result.update(ready=False, issues=["pending"])
        if args[5] == "trader.forward_replay":
            result = {
                "through": "close",
                "recorded_minutes": 390,
                "expected_minutes": 390,
                "fx_snapshots": 10,
                "usable_fx_snapshots": 1,
                "fx_seconds_covered": 23400,
                "raw_complete_minutes": {},
                "replay_complete_minutes": {},
                "reference_issues": {},
                "reference_gaps": {},
                "missing_quote_archives": [],
                "blocked_from_minute": {},
                "book_b": [],
                "ai_queue": [],
                "signals": [{"quote": "licensed"}],
            }
        return SimpleNamespace(
            returncode=int(not result.get("ready", True)), stdout=json.dumps(result)
        )

    monkeypatch.setattr(verify, "run", run)
    assert verify.main() == 1
    assert [c[5] for c in calls if c[0] == "docker"] == [
        "trader.forward_status",
        "trader.forward_status",
        "trader.eligibility",
        "trader.qualification_check",
        "trader.forward_replay",
    ]
    assert calls[-1][6:] == ("2026-12-29", "--stored-only")
    assert "licensed" not in capsys.readouterr().out
