import sys

from . import config, db, telemetry


def main():
    command = sys.argv[1]
    if command == "store":
        from .history import main as store

        sys.argv.pop(1)
        return store()
    db.migrate()
    telemetry.configure(command)
    if command == "worker":
        from .worker import broker_loop

        broker_loop()
    elif command == "web":
        import uvicorn

        options = (
            {"ssl_keyfile": "/tls/key.pem", "ssl_certfile": "/tls/cert.pem"} if config.LIVE else {}
        )
        uvicorn.run(
            "trader.api:app",
            host="0.0.0.0",
            port=8080,
            proxy_headers=False,
            access_log=False,
            **options,
        )
    else:
        raise SystemExit("Expected web, worker or store")


if __name__ == "__main__":
    main()
