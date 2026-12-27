"""Prepare the paper Client Portal Gateway from the tested IBKR distribution."""

import hashlib
import os
import secrets
import subprocess
import tempfile
from pathlib import Path
from string import Template
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[1]
ARCHIVE = ROOT / "clientportal.gw.zip"
GATEWAY = ROOT / "clientportal.gw"
SHA256 = "2f2d380b2f9424520ff5f9c11fe45e82ef39459329ac056258a3274bea6f76f9"


def create_certificate(root, password):
    # Keep the password out of process arguments, Compose and Docker metadata.
    subprocess.run(
        [
            "docker",
            "run",
            "--rm",
            "-i",
            "--network",
            "none",
            "--cap-drop",
            "ALL",
            "--user",
            f"{os.getuid()}:{os.getgid()}",
            "-v",
            f"{root}:/config",
            "eclipse-temurin:11-jre",
            "bash",
            "-ec",
            r"""
            umask 077
            read -r STORE_PASS
            export STORE_PASS
            keytool -genkeypair -alias localhost -keyalg RSA -keysize 3072 -validity 365 \
                -dname CN=localhost -ext SAN=dns:localhost,ip:127.0.0.1,dns:host.docker.internal \
                -storetype JKS -keystore /config/paper.jks \
                -storepass:env STORE_PASS -keypass:env STORE_PASS >&2
            keytool -exportcert -alias localhost -keystore /config/paper.jks \
                -storepass:env STORE_PASS -file /config/leaf.der
            """,
        ],
        input=(password + "\n").encode(),
        check=True,
    )
    return hashlib.sha256((root / "leaf.der").read_bytes()).hexdigest()


def main():
    os.umask(0o077)
    override = ROOT / "compose.override.yaml"
    if override.exists():
        override = ROOT / "compose.local-ibkr.yaml"
    if GATEWAY.exists() or override.exists():
        raise SystemExit("Existing gateway or local gateway override. Refusing to overwrite it.")
    if not ARCHIVE.is_file() or hashlib.sha256(ARCHIVE.read_bytes()).hexdigest() != SHA256:
        raise SystemExit("Missing or unrecognised clientportal.gw.zip. See docs/ibkr.md.")

    with tempfile.TemporaryDirectory(dir=ROOT, prefix=".ibkr-") as temp:
        gateway = Path(temp) / "clientportal.gw"
        with ZipFile(ARCHIVE) as archive:
            archive.extractall(gateway)
        (gateway / "bin/run.sh").chmod(0o700)
        (gateway / "logs").mkdir()
        root = gateway / "root"
        password = secrets.token_hex(24)
        pin = create_certificate(root, password)
        config = (root / "conf.yaml").read_text()
        config = config.replace("listenPort: 5000", "listenPort: 5001")
        config = config.replace("vertx.jks", "paper.jks").replace("mywebapi", password)
        config = config.replace('origin.allowed: "*"', 'origin.allowed: "https://localhost:5001"')
        config = (
            config.split("    ips:")[0]
            + """    ips:
      allow:
        - 127.0.0.1
        - 172.23.0.1
"""
        )
        (root / "conf.local.yaml").write_text(config)
        log = root / "logback.xml"
        log.write_text(
            log.read_text()
            .replace('level="INFO"', 'level="OFF"')
            .replace('level="DEBUG"', 'level="WARN"')
        )
        gateway.rename(GATEWAY)

    template = Template((ROOT / "compose.ibkr.yaml.in").read_text())
    with override.open("x") as output:
        output.write(template.substitute(IBKR_PIN=pin, IBKR_UID=os.getuid(), IBKR_GID=os.getgid()))
    print(f"Created {override.name}. Gateway certificate SHA-256: {pin}")


if __name__ == "__main__":
    main()
