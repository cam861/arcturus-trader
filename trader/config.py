import os
from pathlib import Path

PROFILE = os.getenv("PROFILE", "paper")
if PROFILE not in ("paper", "live"):
    raise RuntimeError("Invalid profile")
LIVE = PROFILE == "live"
GATEWAY = "ib-gateway"
GATEWAY_PORT = 4003 if LIVE else 4004
CLIENT_ID = 17
SECRET_DIR = Path("/run/arcturus")


def secret(name: str) -> str:
    return (SECRET_DIR / name).read_text().strip()
