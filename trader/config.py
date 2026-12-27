import os
from pathlib import Path

PROFILE = os.getenv("PROFILE", "paper")
if PROFILE not in ("paper", "live"):
    raise RuntimeError("Invalid profile")
LIVE = PROFILE == "live"
ROOT = Path("/data")
STORE_ID = os.getenv("STORE_ID", "")
GATEWAY = os.getenv("GATEWAY", "https://host.docker.internal:5000/v1/api")
PIN = os.getenv("GATEWAY_CERT_SHA256") or None
SECRET_DIR = Path("/run/arcturus")


def secret(name: str) -> str:
    return (SECRET_DIR / name).read_text().strip()
