import os
from pathlib import Path

PROFILE = os.getenv("PROFILE", "paper")
if PROFILE not in ("paper", "live"):
    raise RuntimeError("Invalid profile")
LIVE = PROFILE == "live"
# Forward simulation and broker execution are mutually exclusive.
FORWARD = os.getenv("FORWARD_SIMULATION") == "enabled"
if FORWARD and (LIVE or os.getenv("PAPER_EXECUTION", "disabled") != "disabled"):
    raise RuntimeError(
        "Forward simulation requires a paper profile with order submission disabled."
    )
GATEWAY = "ib-gateway"
GATEWAY_PORT = 4003 if LIVE else 4004
CLIENT_ID = 17
SECRET_DIR = Path("/run/arcturus")


def secret(name: str) -> str:
    return (SECRET_DIR / name).read_text().strip()
