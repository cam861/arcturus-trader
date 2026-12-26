"""Provision once with a write-capable OP identity. Bootstrap only reads named fields."""

import json
import os
import secrets
import subprocess
import sys
from pathlib import Path

import pyotp
from argon2 import PasswordHasher


def op(*args, template=None):
    result = subprocess.run(
        ["op", "item", *args, "--vault", os.environ["OP_VAULT"], "--format=json"],
        input=json.dumps(template) if template else "",
        capture_output=True,
        check=False,
        text=True,
        timeout=60,
    )
    if result.returncode:
        raise SystemExit(
            f"1Password CLI could not {args[0]} the requested items. Check network and vault permissions."
        )
    return json.loads(result.stdout)


def provision(prefix, live):
    existing = {item["title"] for item in op("list")}
    password = secrets.token_urlsafe(24)
    items = {
        "Owner": {"password": password, "owner_hash": PasswordHasher().hash(password)},
        "Service": {"db_password": secrets.token_urlsafe(32), "session_key": secrets.token_hex(32)},
        "Providers": {"massive_key": "UNSET", "ibkr_account": "UNSET"},
    }
    if live:
        items["Owner"]["totp_secret"] = pyotp.random_base32()
    for name, values in items.items():
        title = f"{prefix} {name}"
        if title in existing:
            print("Kept", title)
            continue
        op(
            "create",
            "-",
            template={
                "title": title,
                "category": "SECURE_NOTE",
                "fields": [
                    {"label": key, "value": value, "type": "CONCEALED"}
                    for key, value in values.items()
                ],
            },
        )
        print("Created", title)


def bootstrap(prefix, live):
    values = {}
    for name, allowed in {
        "Service": ["db_password", "session_key"],
        "Owner": ["owner_hash"] + (["totp_secret"] if live else []),
        "Providers": ["ibkr_account", "massive_key"],
    }.items():
        title = f"{prefix} {name}"
        item = op("get", title, "--reveal")
        fields = {f["label"]: f.get("value", "") for f in item["fields"] if f.get("label")}
        for key in allowed:
            value = fields.get(key, "").strip()
            if not value or value == "UNSET":
                if name != "Providers":
                    raise SystemExit(f"Missing {title}/{key}")
                value = ""
            values[key] = value

    distribute(values)


def distribute(values):
    # Distinct tmpfs volumes. Never expose the service token or owner password.
    for service, uid, fields in [
        ("db", 70, ["db_password"]),
        ("web", 10001, ["db_password", "session_key", "owner_hash", "totp_secret"]),
        ("worker", 10001, ["db_password", "ibkr_account", "massive_key"]),
    ]:
        for field in fields:
            path = Path("/out", service, field)
            temp = path.with_suffix(".new")
            temp.write_text(values.get(field, ""))
            temp.chmod(0o400)
            os.chown(temp, uid, uid)
            temp.replace(path)


if __name__ == "__main__":
    os.umask(0o077)
    profile = os.environ["PROFILE"]
    if profile not in ("paper", "live"):
        raise SystemExit("Invalid profile")
    commands = {"provision": provision, "bootstrap": bootstrap}
    commands[sys.argv[1]](f"Arcturus Trader {profile.title()}", profile == "live")
