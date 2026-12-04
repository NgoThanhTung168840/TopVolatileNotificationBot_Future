"""R4 reconciliation evidence and production-gate primitives."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from enum import StrEnum

from .rapid_detection import RapidWindowEvaluation


@dataclass(frozen=True, slots=True)
class ReconciliationRow:
    sample: int
    symbol: str
    event_time_ms: int
    reference_age_ms: int
    engine_return_percent: Decimal
    independent_return_percent: Decimal

    @property
    def exact_match(self) -> bool:
        return self.engine_return_percent == self.independent_return_percent


def reconcile_window(sample: int, evaluation: RapidWindowEvaluation) -> ReconciliationRow:
    if sample <= 0:
        raise ValueError("sample must be positive")
    independent = (
        (evaluation.current.price - evaluation.reference_60s.price)
        / evaluation.reference_60s.price
        * Decimal("100")
    )
    return ReconciliationRow(
        sample,
        evaluation.current.symbol,
        evaluation.current.event_time_ms,
        evaluation.current.event_time_ms - evaluation.reference_60s.event_time_ms,
        evaluation.return_60s,
        independent,
    )


class EvidenceStatus(StrEnum):
    NOT_RUN = "NOT_RUN"
    PASS = "PASS"
    FAIL = "FAIL"
    BLOCKED = "BLOCKED"


@dataclass(frozen=True, slots=True)
class RapidProductionEvidence:
    repository_gates: EvidenceStatus
    accelerated_soak: EvidenceStatus
    live_reconciliation_30: EvidenceStatus
    real_dry_run_24h: EvidenceStatus
    telegram_test_chat_canary: EvidenceStatus
    explicit_owner_approval: EvidenceStatus

    @property
    def production_go(self) -> bool:
        return all(
            status is EvidenceStatus.PASS
            for status in (
                self.repository_gates,
                self.accelerated_soak,
                self.live_reconciliation_30,
                self.real_dry_run_24h,
                self.telegram_test_chat_canary,
                self.explicit_owner_approval,
            )
        )


def repository_candidate_evidence() -> RapidProductionEvidence:
    """Repository completion never fabricates live/pilot evidence."""
    return RapidProductionEvidence(
        EvidenceStatus.PASS,
        EvidenceStatus.NOT_RUN,
        EvidenceStatus.NOT_RUN,
        EvidenceStatus.NOT_RUN,
        EvidenceStatus.BLOCKED,
        EvidenceStatus.NOT_RUN,
    )
