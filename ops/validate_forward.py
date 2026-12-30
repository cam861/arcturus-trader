"""Check the existing local paper deployment in order. Never start or modify services."""

import argparse
import json
import os
import subprocess
import sys
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PROJECT = "arcturus-tws"
DRIVE = Path("/Volumes/Arcturus")
URL = "http://127.0.0.1:8080"


def run(*args, timeout=60):
    return subprocess.run(
        args, check=False, cwd=ROOT, capture_output=True, text=True, timeout=timeout
    )


def require(condition, message):
    if not condition:
        raise SystemExit(message)


def topology():
    require(
        DRIVE.is_mount() and (DRIVE / "rustfs-data").is_dir(),
        "PRO-141 needs the mounted Arcturus drive and existing rustfs-data directory.",
    )
    require(
        not os.getenv("DOCKER_HOST")
        and run("docker", "context", "show").stdout.strip() == "desktop-linux",
        "Use local Docker Desktop.",
    )
    containers = {}
    for service in ("worker", "web", "db", "rustfs", "ib-gateway"):
        result = run(
            "docker",
            "ps",
            "-q",
            "--filter",
            f"label=com.docker.compose.project={PROJECT}",
            "--filter",
            f"label=com.docker.compose.service={service}",
        )
        ids = result.stdout.split()
        require(
            result.returncode == 0 and len(ids) == 1,
            f"Expected one running {PROJECT} {service}. Found {len(ids)}.",
        )
        containers[service] = json.loads(run("docker", "inspect", ids[0]).stdout)[0]
    gateway = containers["ib-gateway"]["Config"]["Env"]
    require(
        "TRADING_MODE=paper" in gateway and "READ_ONLY_API=yes" in gateway,
        "Gateway is not confirmed read-only paper.",
    )
    require(
        containers["worker"]["Image"] == containers["web"]["Image"], "Worker and web images differ."
    )
    require(
        any(
            m["Destination"] == "/var/lib/postgresql/data" and m.get("Name") == PROJECT + "_journal"
            for m in containers["db"]["Mounts"]
        ),
        "Unexpected journal mount.",
    )
    require(
        any(
            m["Destination"] == "/data" and m["Source"] == str(DRIVE / "rustfs-data")
            for m in containers["rustfs"]["Mounts"]
        ),
        "Unexpected RustFS mount.",
    )
    print(
        "PRO-141",
        datetime.now(UTC).isoformat(),
        "read-only paper Gateway, one worker, image",
        containers["worker"]["Image"],
        flush=True,
    )
    return {service: containers[service]["Id"] for service in ("worker", "web")}


def diagnostic(container, module, *args):
    result = run(
        "docker", "exec", container, "python", "-m", "trader." + module, *args, timeout=1200
    )
    require(
        result.returncode in (0, 1) and result.stdout.strip(),
        f"{module} failed. Check the deployed image, journal and storage.",
    )
    return json.loads(result.stdout)


def replay_summary(data):
    # Raw replay contains licensed quotes and prices. Retain only coverage and outcomes.
    summary = {
        k: data[k]
        for k in (
            "through",
            "recorded_minutes",
            "expected_minutes",
            "fx_snapshots",
            "usable_fx_snapshots",
            "fx_seconds_covered",
            "raw_complete_minutes",
            "replay_complete_minutes",
            "reference_issues",
            "reference_gaps",
            "missing_quote_archives",
            "blocked_from_minute",
            "book_b",
            "ai_queue",
        )
    }
    summary["signals"] = len(data["signals"])
    summary["ready"] = bool(
        data["recorded_minutes"] == data["expected_minutes"]
        and data["fx_seconds_covered"] == data["expected_minutes"] * 60
        and not data["missing_quote_archives"]
        and not data["reference_issues"]
        and not data["blocked_from_minute"]
    )
    return summary


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--massive",
        action="store_true",
        help="Use the worker's read-only Massive client for 29 Dec replacement bars",
    )
    args = parser.parse_args()
    ids = topology()
    source = {
        str(p.relative_to(ROOT)): sha256(p.read_bytes()).hexdigest()
        for p in [*(ROOT / "trader").glob("*.py"), ROOT / "pyproject.toml", ROOT / "uv.lock"]
    }
    ready = True
    mappings = set()
    for service in ("worker", "web"):
        status = diagnostic(ids[service], "forward_status", service)
        require(status.pop("source") == source, f"PRO-141 {service} differs from local source.")
        print("PRO-141", service, json.dumps(status), flush=True)
        mappings.add(status["mapping"])
        ready &= status["ready"]

    health = run("curl", "--noproxy", "*", "--fail", "--silent", "--max-time", "5", URL + "/health")
    require(
        health.returncode == 0 and json.loads(health.stdout).get("ready"),
        "PRO-141 local console health check failed.",
    )
    ui = run("node", "frontend/tests/console-smoke.mjs", URL)
    print(
        "PRO-141 served console, synthetic API",
        "OK"
        if not ui.returncode
        else "FAILED (check Playwright and Chromium or run console-smoke.mjs directly)",
        flush=True,
    )
    ready &= ui.returncode == 0
    for issue, module in [("PRO-142", "eligibility"), ("PRO-157", "qualification_check")]:
        report = diagnostic(ids["worker"], module)
        print(issue, json.dumps(report), flush=True)
        mappings.add(report.get("mapping"))
        ready &= report["ready"]
    if len(mappings) != 1 or not all(mappings):
        print("Missing or changed mapping between checks. Repeat after reconciliation.")
        ready = False

    flags = [] if args.massive else ["--stored-only"]
    data = diagnostic(ids["worker"], "forward_replay", "2026-12-29", *flags)
    summary = replay_summary(data)
    print(
        "PRO-144 counterfactual only",
        "Massive API" if args.massive else "stored references",
        json.dumps(summary),
    )
    return 0 if ready and summary["ready"] else 1


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (OSError, subprocess.SubprocessError, ValueError, KeyError, IndexError) as exc:
        sys.exit(f"Check incomplete ({type(exc).__name__}). Verify Docker, Node and app versions.")
