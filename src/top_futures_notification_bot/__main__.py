"""Safe skeleton entry point; scheduling is intentionally deferred."""

from __future__ import annotations

import asyncio
import contextlib
import os
import signal

from .config import ConfigurationError, Settings
from .env_file import EnvFileError, load_env_file
from .logging_utils import configure_logging
from .service import compose_service


async def _serve(settings: Settings) -> None:
    service = compose_service(settings)
    loop = asyncio.get_running_loop()
    stopping = asyncio.Event()

    def request_stop() -> None:
        stopping.set()

    for signum in (signal.SIGINT, signal.SIGTERM):
        with contextlib.suppress(NotImplementedError, RuntimeError):
            loop.add_signal_handler(signum, request_stop)
    running = asyncio.create_task(service.run())
    await stopping.wait()
    await service.shutdown(timeout_seconds=float(settings.batch_timeout_seconds))
    await asyncio.gather(running, return_exceptions=True)


def main() -> int:
    """Validate configuration and prove clean startup/shutdown without network I/O."""

    try:
        load_env_file(os.environ)
        settings = Settings.from_env(os.environ)
    except (ConfigurationError, EnvFileError) as exc:
        logger = configure_logging("ERROR")
        logger.error("configuration_invalid: %s", exc)
        return 2

    logger = configure_logging(
        settings.log_level,
        secrets=(
            settings.telegram_bot_token or "",
            settings.telegram_chat_id or "",
            settings.telegram_admin_chat_id or "",
        ),
    )
    if os.environ.get("TOP_FUTURES_RUN_SERVICE", "").strip().lower() in {"1", "true", "yes"}:
        logger.info("service_started dry_run=%s", settings.dry_run)
        with contextlib.suppress(KeyboardInterrupt):
            asyncio.run(_serve(settings))
        logger.info("service_stopped reason=signal")
    else:
        logger.info("service_validated dry_run=%s run_gate=closed", settings.dry_run)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
