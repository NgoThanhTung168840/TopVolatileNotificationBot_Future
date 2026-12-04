"""R4 reconciliation evidence and production-gate primitives."""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from enum import StrEnum

from .rapid_detection import RapidWindowEvaluation
from .rapid_event_parser import RapidPriceObservation


@dataclass(frozen=True, slots=True)
class ReconciliationRow:
    sample_id: int
    capture_utc: str
    source: str
    schema: str
    symbol: str
    current_event_time_ms: int
    cutoff_event_time_ms: int
    reference_event_time_ms: int
    engine_return_percent: Decimal
    oracle_return_percent: Decimal
    delta_percent: Decimal
    valid: bool

    @property
    def exact_match(self) -> bool:
        return self.valid and self.delta_percent == 0


@dataclass(frozen=True, slots=True)
class OracleEvaluation:
    reference_event_time_ms: int
    return_percent: Decimal


class IndependentEventTimeOracle:
    """Bounded event-time oracle intentionally independent from RapidRingBuffers."""

    def __init__(
        self, *, window_ms: int = 60_000, tolerance_ms: int = 10_000, item_cap: int = 120
    ) -> None:
        if window_ms <= 0 or tolerance_ms < 0 or item_cap < 2:
            raise ValueError("invalid oracle policy")
        self._window_ms, self._tolerance_ms, self._item_cap = window_ms, tolerance_ms, item_cap
        self._events: dict[str, deque[RapidPriceObservation]] = {}

    def accept(self, observation: RapidPriceObservation) -> OracleEvaluation | None:
        events = self._events.setdefault(observation.symbol, deque())
        if events and observation.event_time_ms <= events[-1].event_time_ms:
            return None
        cutoff = observation.event_time_ms - self._window_ms
        reference = max(
            (item for item in events if item.event_time_ms <= cutoff),
            key=lambda item: item.event_time_ms,
            default=None,
        )
        events.append(observation)
        retention = cutoff - self._tolerance_ms
        while events and events[0].event_time_ms < retention:
            events.popleft()
        while len(events) > self._item_cap:
            events.popleft()
        if reference is None or cutoff - reference.event_time_ms > self._tolerance_ms:
            return None
        value = (observation.price - reference.price) / reference.price * Decimal("100")
        return OracleEvaluation(reference.event_time_ms, value)


def reconcile_window(
    sample: int,
    evaluation: RapidWindowEvaluation,
    *,
    oracle: OracleEvaluation | None = None,
    capture_utc: str | None = None,
) -> ReconciliationRow:
    if sample <= 0:
        raise ValueError("sample must be positive")
    if oracle is None:
        independent = (
            (evaluation.current.price - evaluation.reference_60s.price)
            / evaluation.reference_60s.price
            * Decimal("100")
        )
        oracle = OracleEvaluation(evaluation.reference_60s.event_time_ms, independent)
    delta = evaluation.return_60s - oracle.return_percent
    return ReconciliationRow(
        sample,
        capture_utc or datetime.now(tz=UTC).isoformat(),
        "wss://fstream.binance.com/!miniTicker@arr",
        "24hrMiniTicker:E/s/c",
        evaluation.current.symbol,
        evaluation.current.event_time_ms,
        evaluation.current.event_time_ms - 60_000,
        oracle.reference_event_time_ms,
        evaluation.return_60s,
        oracle.return_percent,
        delta,
        evaluation.reference_60s.event_time_ms == oracle.reference_event_time_ms and delta == 0,
    )


class EvidenceStatus(StrEnum):
    NOT_RUN = "NOT_RUN"
    PASS = "PASS"
    FAIL = "FAIL"
    BLOCKED = "BLOCKED"


@dataclass(frozen=True, slots=True)
class RapidProductionEvidence:
    repository_gates: EvidenceStatus
    fault_matrix: EvidenceStatus
    full_universe_load: EvidenceStatus
    accelerated_soak: EvidenceStatus
    rollback_outage_token_rotation: EvidenceStatus
    live_reconciliation_30: EvidenceStatus
    real_dry_run_24h: EvidenceStatus
    telegram_test_chat_canary: EvidenceStatus
    pilot_3_to_7_days: EvidenceStatus
    baseline_periodic_readiness: EvidenceStatus
    approved_config: EvidenceStatus
    explicit_owner_approval: EvidenceStatus

    @property
    def production_go(self) -> bool:
        return all(
            status is EvidenceStatus.PASS
            for status in (
                self.repository_gates,
                self.fault_matrix,
                self.full_universe_load,
                self.accelerated_soak,
                self.rollback_outage_token_rotation,
                self.live_reconciliation_30,
                self.real_dry_run_24h,
                self.telegram_test_chat_canary,
                self.pilot_3_to_7_days,
                self.baseline_periodic_readiness,
                self.approved_config,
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
        EvidenceStatus.NOT_RUN,
        EvidenceStatus.NOT_RUN,
        EvidenceStatus.NOT_RUN,
        EvidenceStatus.BLOCKED,
        EvidenceStatus.NOT_RUN,
        EvidenceStatus.NOT_RUN,
        EvidenceStatus.NOT_RUN,
        EvidenceStatus.NOT_RUN,
    )
