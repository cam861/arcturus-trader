"""Provision once with a write-capable OP identity. Bootstrap only reads named fields."""

import json
import os
import secrets
import subprocess
import sys
from pathlib import Path

import pyotp
from argon2 import PasswordHasher

from trader.accounts import valid_account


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


def provider_items(prefix, live):
    if live:
        return {"ibkr_account": f"{prefix} Providers", "massive_key": f"{prefix} Providers"}
    return {"ibkr_account": "IBKR", "massive_key": "Massive"}


def read_field(title, field):
    path = f"{title}/{field}"
    try:
        result = subprocess.run(
            ["op", "read", f"op://{os.environ['OP_VAULT']}/{path}"],
            capture_output=True,
            check=False,
            text=True,
            timeout=60,
        )
    except subprocess.TimeoutExpired:
        raise SystemExit(f"1Password timed out reading {path}.") from None
    if result.returncode:
        raise SystemExit(f"Cannot read {path}. Check connectivity, item label and vault access.")
    value = result.stdout.strip()
    return "" if value == "UNSET" else value


def read_providers(prefix, live):
    fields = {key: read_field(title, key) for key, title in provider_items(prefix, live).items()}
    account = fields["ibkr_account"]
    profile = "live" if live else "paper"
    if account and not valid_account(account, profile):
        raise SystemExit(f"ibkr_account does not match the {profile} profile.")
    return fields


def check_providers(prefix, live):
    fields = read_providers(prefix, live)
    for key, title in provider_items(prefix, live).items():
        print(f"{title}/{key}:", "configured" if fields[key] else "unset")


def provision(prefix, live):
    existing = {item["title"] for item in op("list")}
    password = secrets.token_urlsafe(24)
    items = {
        f"{prefix} Owner": {"password": password, "owner_hash": PasswordHasher().hash(password)},
        f"{prefix} Service": {
            "db_password": secrets.token_urlsafe(32),
            "session_key": secrets.token_hex(32),
        },
    }
    if live:
        items[f"{prefix} Owner"]["totp_secret"] = pyotp.random_base32()
    else:
        items[f"{prefix} AI"] = {"openai_key": "UNSET", "alert_webhook": "UNSET"}
    for key, title in provider_items(prefix, live).items():
        items.setdefault(title, {})[key] = "UNSET"
    for title, values in items.items():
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


def s3_settings():
    """Only bootstrap reads credentials. Local Compose supplies Docker secrets."""
    if os.getenv("S3_ENDPOINT"):
        settings = {
            "endpoint": os.environ["S3_ENDPOINT"],
            "bucket": os.environ["S3_BUCKET"],
            "access_key": Path("/run/secrets/access_key").read_text().strip(),
            "secret": Path("/run/secrets/secret").read_text().strip(),
        }
    else:
        item = os.getenv("S3_ITEM", "S3")
        # Existing vault entries may use the labels from the original import.
        fields = {f["label"]: f.get("value") for f in op("get", item)["fields"] if f.get("label")}
        settings = {
            "bucket": fields.get("bucket"),
            "endpoint": fields.get("endpoint") or fields.get("s3-api"),
            "access_key": fields.get("access_key") or fields.get("access-key"),
            "secret": fields.get("secret") or fields.get("secret-access-key"),
        }
        if fields.get("region"):
            settings["region"] = fields["region"]
    if not all(settings.values()):
        raise SystemExit("Missing S3 bucket, endpoint, access_key or secret.")
    settings["region"] = os.getenv("S3_REGION") or settings.get("region", "us-east-1")
    return json.dumps(settings)


def bootstrap(prefix, live):
    values = read_providers(prefix, live)
    for name, allowed in {
        "Service": ["db_password", "session_key"],
        "Owner": ["owner_hash"] + (["totp_secret"] if live else []),
    }.items():
        title = f"{prefix} {name}"
        for key in allowed:
            values[key] = read_field(title, key)
            if not values[key]:
                raise SystemExit(f"Missing {title}/{key}")
    for switch, key in (("AI_ENABLED", "openai_key"), ("ALERTS_ENABLED", "alert_webhook")):
        if not live and os.getenv(switch) == "enabled":
            values[key] = read_field(f"{prefix} AI", key)
    values["s3"] = s3_settings()
    distribute(values)


def distribute(values):
    # Distinct tmpfs volumes. Never expose the service token or owner password.
    for service, uid, fields in [
        ("db", 70, ["db_password"]),
        ("web", 10001, ["db_password", "session_key", "owner_hash", "totp_secret"]),
        (
            "worker",
            10001,
            ["db_password", "ibkr_account", "massive_key", "openai_key", "alert_webhook", "s3"],
        ),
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
    commands = {"provision": provision, "bootstrap": bootstrap, "check-providers": check_providers}
    commands[sys.argv[1]](f"Arcturus Trader {profile.title()}", profile == "live")
