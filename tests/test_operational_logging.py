from __future__ import annotations

import logging
import os
import tempfile
import unittest
from logging.handlers import RotatingFileHandler
from pathlib import Path

from top_futures_notification_bot.logging_utils import add_rotating_file_handler


class OperationalLoggingTests(unittest.TestCase):
    def test_d7_log_01_rotation_retention_and_redaction(self) -> None:
        token = "123456:" + "ABCDEFGHIJKLMNOPQRSTUVWXYZabcd"
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            log = root / "service.log"
            old = root / "service.log.3"
            unrelated = root / "unrelated.log.3"
            old.write_text("old", encoding="utf-8")
            unrelated.write_text("keep", encoding="utf-8")
            os.utime(old, (0, 0))
            os.utime(unrelated, (0, 0))
            logger = logging.getLogger(f"wave7-{id(self)}")
            logger.handlers.clear()
            logger.setLevel(logging.INFO)
            logger.propagate = False
            add_rotating_file_handler(
                logger,
                path=log,
                max_file_mb=1,
                backup_count=3,
                retention_days=3,
                secrets=(token,),
                epoch_seconds=400_000,
            )
            logger.info("url=https://api.telegram.org/bot%s/sendMessage", token)
            for handler in logger.handlers:
                handler.flush()
            self.assertNotIn(token, log.read_text(encoding="utf-8"))
            self.assertFalse(old.exists())
            self.assertTrue(unrelated.exists())
            handler = logger.handlers[0]
            assert isinstance(handler, RotatingFileHandler)
            self.assertEqual(handler.maxBytes, 1024 * 1024)
            self.assertEqual(handler.backupCount, 3)
            handler.close()
