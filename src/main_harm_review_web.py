"""Entry point for the reviewer web UI (src/api/): `python src/main_harm_review_web.py`.

Logging is configured here and only here, as in the CLI. The server binds to this machine
(Web:Host, default 127.0.0.1) because the pages carry item text and identity is still a typed
name: a non-loopback address is refused unless Web:AllowRemote is true, which should wait for
ABP sign-in. One worker process, because the CSRF key lives in the process.
"""

import argparse
import ipaddress
import logging
import sys
from datetime import datetime

from utils.config_loader import config

logger = logging.getLogger(__name__)

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8765


def configure_logging() -> None:
    log_dir = config.resolve_path(config.get("LogDirectory", "logs"))
    log_dir.mkdir(parents=True, exist_ok=True)
    log_file = log_dir / ("harm_review_web_%s.log" % datetime.now().strftime("%Y%m%d_%H%M%S"))
    formatter = logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s")
    root = logging.getLogger()
    root.setLevel(config.get("LogLevel", "INFO"))
    for handler in (logging.FileHandler(log_file, encoding="utf-8"), logging.StreamHandler()):
        handler.setFormatter(formatter)
        root.addHandler(handler)
    logging.getLogger("azure").setLevel(logging.WARNING)
    # Our request log line (api/__init__.py) replaces uvicorn's access log, which would duplicate it.
    logging.getLogger("uvicorn.access").setLevel(logging.WARNING)


def is_loopback(host: str) -> bool:
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def bind_problem(host: str, allow_remote: bool) -> str | None:
    if is_loopback(host) or allow_remote:
        return None
    return ("refusing to listen on %s: the pages show item text and identity is a typed name until ABP "
            "sign-in is in place. Use 127.0.0.1, or set Web:AllowRemote to true deliberately." % host)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Reviewer web UI for stored harm reviews (synthetic data only).")
    parser.add_argument("--host", default=config.get("Web:Host", DEFAULT_HOST))
    parser.add_argument("--port", type=int, default=int(config.get("Web:Port", DEFAULT_PORT)))
    args = parser.parse_args(sys.argv[1:] if argv is None else argv)
    problem = bind_problem(args.host, bool(config.get("Web:AllowRemote", False)))
    if problem:
        print(problem, file=sys.stderr)
        return 2
    configure_logging()
    from services import telemetry_newrelic_service
    from utils import telemetry

    if telemetry_newrelic_service.web_apm_enabled():
        try:
            telemetry_newrelic_service.endpoint(), telemetry_newrelic_service.license_key()
        except telemetry.TelemetryConfigError as exc:
            logger.error("%s", exc)
            print("not configured: %s" % exc, file=sys.stderr)
            return 2

    import uvicorn

    from api import app

    logger.info("reviewer UI on http://%s:%d/", args.host, args.port)
    uvicorn.run(app, host=args.host, port=args.port, workers=1, log_config=None, proxy_headers=False,
                server_header=False)
    return 0


if __name__ == "__main__":
    sys.exit(main())
