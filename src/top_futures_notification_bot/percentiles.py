"""Deterministic exact average-rank percentiles."""

from __future__ import annotations

from collections.abc import Mapping
from decimal import Decimal


def average_rank_percentiles(values: Mapping[str, Decimal]) -> Mapping[str, Decimal]:
    if not values:
        raise ValueError("percentile input must not be empty")
    if any(not value.is_finite() for value in values.values()):
        raise ValueError("percentile values must be finite")
    count = len(values)
    if count == 1:
        return {next(iter(values)): Decimal("50")}
    sorted_items = sorted(values.items(), key=lambda item: (item[1], item[0]))
    result: dict[str, Decimal] = {}
    index = 0
    while index < count:
        end = index + 1
        while end < count and sorted_items[end][1] == sorted_items[index][1]:
            end += 1
        average_rank = (Decimal(index + 1) + Decimal(end)) / 2
        percentile = Decimal("100") * (average_rank - 1) / Decimal(count - 1)
        for tied_index in range(index, end):
            result[sorted_items[tied_index][0]] = percentile
        index = end
    return result
