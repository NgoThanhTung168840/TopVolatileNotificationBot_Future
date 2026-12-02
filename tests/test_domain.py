from __future__ import annotations

import unittest
from decimal import Decimal

from top_futures_notification_bot.domain import (
    DomainValidationError,
    ReasonCode,
    Result,
    parse_decimal,
    parse_timestamp_ms,
)


class DomainTests(unittest.TestCase):
    def test_d1_dom_01_decimal_parser(self) -> None:
        self.assertEqual(parse_decimal("1.2300", field_name="price"), Decimal("1.2300"))
        self.assertEqual(parse_decimal(10, field_name="count"), Decimal("10"))
        for invalid in (
            None,
            True,
            1.2,
            "NaN",
            "Infinity",
            "-Infinity",
            "1e3",
            "1E+3",
            "1,000.50",
            "1,5",
            "",
            "   ",
            object(),
        ):
            with self.subTest(invalid=invalid), self.assertRaises(DomainValidationError):
                parse_decimal(invalid, field_name="price")

    def test_d1_dom_01_timestamp_parser(self) -> None:
        self.assertEqual(
            parse_timestamp_ms(1_700_000_000_000, field_name="time"), 1_700_000_000_000
        )
        for invalid in (
            None,
            True,
            0,
            -1,
            946_684_799_999,
            4_102_444_800_000,
            "1700000000000",
            1.2,
        ):
            with self.subTest(invalid=invalid), self.assertRaises(DomainValidationError):
                parse_timestamp_ms(invalid, field_name="time")

    def test_result_requires_exactly_one_branch(self) -> None:
        success = Result.success(Decimal("1"))
        failure: Result[Decimal] = Result.failure(ReasonCode.INVALID_LOW, "low=0")
        self.assertTrue(success.is_success)
        self.assertFalse(failure.is_success)
        with self.assertRaises(ValueError):
            Result[Decimal]()
        with self.assertRaises(ValueError):
            Result(value=Decimal("1"), reason=ReasonCode.INVALID_LOW)


if __name__ == "__main__":
    unittest.main()
