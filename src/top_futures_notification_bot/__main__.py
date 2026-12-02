"""Safe skeleton entry point; scheduling is intentionally deferred."""

from __future__ import annotations

import os

from .config import ConfigurationError, Settings
from .logging_utils import configure_logging


def main() -> int:
    """Validate configuration and prove clean startup/shutdown without network I/O."""

    try:
        settings = Settings.from_env(os.environ)
    except ConfigurationError as exc:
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
    logger.info("service_started dry_run=%s network_calls=disabled", settings.dry_run)
    logger.info("service_stopped reason=foundation_skeleton")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
