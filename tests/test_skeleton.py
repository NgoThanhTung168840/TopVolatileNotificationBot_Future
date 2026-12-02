from __future__ import annotations

import unittest
from unittest.mock import patch

from top_futures_notification_bot.__main__ import main


class SkeletonTests(unittest.TestCase):
    def test_clean_startup_and_shutdown_without_network(self) -> None:
        with patch.dict("os.environ", {}, clear=True):
            self.assertEqual(main(), 0)


if __name__ == "__main__":
    unittest.main()
