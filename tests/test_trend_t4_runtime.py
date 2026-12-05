from __future__ import annotations

import asyncio
import sys
from contextlib import asynccontextmanager

import pytest

from tests.test_trend_t3_verifier import candidate as verified_candidate
from tests.test_trend_t3_verifier import run_immediate
from tests.test_trend_t3_verifier import verifier as rest_verifier
from top_futures_notification_bot.config import ConfigurationError, Settings
from top_futures_notification_bot.rapid_alerting import RapidRateCap, ResourceArbiter
from top_futures_notification_bot.service import compose_service
from top_futures_notification_bot.telegram import DeliveryResult
from top_futures_notification_bot.trend_features import TrendCandle, TrendDirection
from top_futures_notification_bot.trend_queue import TrendCandidate, TrendPendingQueue
from top_futures_notification_bot.trend_runtime import (
    TrendClosedCandleBuffer,
    TrendEvaluation,
    TrendRuntime,
    TrendRuntimeReason,
    parse_closed_kline_frame,
)
from top_futures_notification_bot.trend_state import TrendEvidence, TrendLifecyclePolicy
from top_futures_notification_bot.trend_verifier import (
    TrendVerificationResult,
    TrendVerifyReason,
)

BASE = 1_800_000_000_000
HASH = "a" * 64


def frame(index: int, *, closed: bool = True, symbol: str = "ABCUSDT") -> dict[str, object]:
    opened = BASE + index * 60_000
    return {
        "E": opened + 59_999,
        "s": symbol,
        "k": {
            "i": "1m",
            "x": closed,
            "t": opened,
            "T": opened + 59_999,
            "o": "1",
            "h": "1.2",
            "l": "0.9",
            "c": "1.1",
            "q": "1000",
            "n": 10,
        },
    }


class NeverVerifier:
    async def verify(self, candidate: TrendCandidate) -> object:
        raise AssertionError(f"shadow must not verify {candidate}")


class NeverSender:
    async def send(self, parts: tuple[str, ...], *, deadline: object) -> DeliveryResult:
        raise AssertionError(f"shadow must not send {parts} {deadline}")


class RecordingSender:
    def __init__(self, result: DeliveryResult) -> None:
        self.result, self.calls = result, 0

    async def send(self, parts: tuple[str, ...], *, deadline: object) -> DeliveryResult:
        assert parts and deadline is not None
        self.calls += 1
        return self.result


class RecordingVerifier:
    def __init__(self, runtime: TrendRuntime | None = None, *, reset_after: bool = False) -> None:
        self.calls, self.runtime, self.reset_after = 0, runtime, reset_after

    async def verify(self, candidate: TrendCandidate) -> TrendVerificationResult:
        self.calls += 1
        result = await rest_verifier().verify(candidate)
        if self.reset_after:
            assert self.runtime is not None
            self.runtime.reset_generation(2)
        return result


class RejectingVerifier:
    def __init__(self, reason: TrendVerifyReason) -> None:
        self.reason = reason

    async def verify(self, candidate: TrendCandidate) -> TrendVerificationResult:
        return TrendVerificationResult(None, self.reason)


class ToggleArbiter(ResourceArbiter):
    def __init__(self) -> None:
        super().__init__()
        self.allowed = False
        self.attempts = 0

    @asynccontextmanager
    async def background_slot(self):  # type: ignore[no-untyped-def]
        self.attempts += 1
        yield self.allowed


def policy() -> TrendLifecyclePolicy:
    return TrendLifecyclePolicy(2, 2, 2, 3, 2, 60, 80, 40)


def evaluator(candles: tuple[TrendCandle, ...], generation: int) -> TrendEvaluation:
    last = candles[-1]
    candidate = TrendCandidate(
        "ABCUSDT",
        TrendDirection.UP,
        last.close_time_ms,
        generation,
        70,
        HASH,
        last.open_time_ms,
        last.close_time_ms,
    )
    return TrendEvaluation(candidate, TrendEvidence(TrendDirection.UP, 70, generation))


def production_evaluator(candles: tuple[TrendCandle, ...], generation: int) -> TrendEvaluation:
    item = verified_candidate()
    item = TrendCandidate(
        item.symbol,
        item.direction,
        item.evaluation_time_ms,
        generation,
        item.score,
        item.policy_hash,
        item.final_open_time_ms,
        item.candle_close_time_ms,
    )
    return TrendEvaluation(item, TrendEvidence(TrendDirection.UP, 80, generation))


def queued_runtime(
    sender: RecordingSender,
    verifier_value: object,
    *,
    rate_cap: RapidRateCap | None = None,
    arbiter: ResourceArbiter | None = None,
) -> TrendRuntime:
    runtime = TrendRuntime(
        enabled=True,
        shadow=False,
        evaluator=production_evaluator,
        policy=policy(),
        verifier=verifier_value,  # type: ignore[arg-type]
        sender=sender,
        arbiter=arbiter or ResourceArbiter(),
        universe=lambda: frozenset({"ABCUSDT"}),
        policy_hash=HASH,
        rate_cap=rate_cap,
    )
    runtime.reset_generation(1)
    for index in range(76):
        run_immediate(runtime.on_frame(frame(index)))
    assert runtime.health_snapshot().queue_depth == 1
    return runtime


def test_closed_kline_parser_rejects_open_and_malformed_frames() -> None:
    assert parse_closed_kline_frame(frame(0, closed=False)) is None
    candle = parse_closed_kline_frame(frame(0))
    assert candle is not None and candle.is_closed and candle.trade_count == 10
    malformed = frame(0)
    malformed["E"] = True
    with pytest.raises(ValueError):
        parse_closed_kline_frame(malformed)


def test_warmup_is_exactly_75_contiguous_closed_candles_and_generation_resets() -> None:
    buffer = TrendClosedCandleBuffer()
    universe = frozenset({"ABCUSDT"})
    for index in range(74):
        candle = parse_closed_kline_frame(frame(index))
        assert candle is not None and buffer.ingest(candle, universe=universe) is None
    final = parse_closed_kline_frame(frame(74))
    assert final is not None and len(buffer.ingest(final, universe=universe) or ()) == 75
    buffer.reset_generation(2)
    assert buffer.generation == 2
    assert buffer.ingest(final, universe=universe) is None


def test_disabled_runtime_is_observationally_inert() -> None:
    runtime = TrendRuntime(
        enabled=False,
        shadow=False,
        evaluator=evaluator,
        policy=policy(),
        verifier=NeverVerifier(),  # type: ignore[arg-type]
        sender=NeverSender(),
        arbiter=ResourceArbiter(),
        universe=lambda: frozenset({"ABCUSDT"}),
    )
    assert run_immediate(runtime.on_frame(frame(0))) is None
    health = runtime.health_snapshot()
    assert not health.running and health.counters.closed_candles == 0


def test_composition_fails_closed_without_authenticated_artifact() -> None:
    with pytest.raises(ConfigurationError, match="authenticated production artifact"):
        compose_service(Settings(trend_shadow_enabled=True))

    with pytest.raises(ConfigurationError, match="requires an explicit trend mode"):
        compose_service(Settings(), trend_runtime_factory=lambda _arbiter: object())


def test_shadow_factory_receives_the_periodic_shared_arbiter() -> None:
    captured: list[ResourceArbiter] = []

    def factory(arbiter: ResourceArbiter) -> TrendRuntime:
        captured.append(arbiter)
        return TrendRuntime(
            enabled=True,
            shadow=True,
            evaluator=evaluator,
            policy=policy(),
            verifier=NeverVerifier(),  # type: ignore[arg-type]
            sender=NeverSender(),
            arbiter=arbiter,
            universe=lambda: frozenset({"ABCUSDT"}),
        )

    service = compose_service(Settings(trend_shadow_enabled=True), trend_runtime_factory=factory)
    assert service.trend_runtime is not None and len(captured) == 1


def test_production_composition_rejects_invalid_injected_runtime() -> None:
    with pytest.raises(ConfigurationError, match="invalid trend runtime composition"):
        compose_service(
            Settings(trend_alert_enabled=True),
            trend_runtime_factory=lambda _arbiter: object(),
        )


def test_generation_reset_invalidates_a_leased_candidate() -> None:
    queue = TrendPendingQueue()
    candidate = TrendCandidate(
        "ABCUSDT", TrendDirection.UP, BASE + 59_999, 1, 70, HASH, BASE, BASE + 59_999
    )
    assert queue.put(candidate)
    lease = queue.lease()
    assert lease is not None
    queue.invalidate_generation(2)
    assert not queue.is_current(lease) and len(queue) == 0


def test_worker_verifies_before_successful_send_and_commits() -> None:
    sender = RecordingSender(DeliveryResult(True, 1, 1))
    verifier_value = RecordingVerifier()
    runtime = queued_runtime(sender, verifier_value)
    assert run_immediate(runtime.process_one(enforce_timeout=False)) is True
    assert verifier_value.calls == 1 and sender.calls == 1
    assert runtime.health_snapshot().counters.delivered == 1


@pytest.mark.parametrize(
    "delivery",
    [
        DeliveryResult(False, 0, 1, 1),
        DeliveryResult(False, 0, 1, None, ambiguous_timeout=True),
    ],
)
def test_worker_failure_or_ambiguous_delivery_never_commits(delivery: DeliveryResult) -> None:
    sender = RecordingSender(delivery)
    runtime = queued_runtime(sender, RecordingVerifier())
    assert run_immediate(runtime.process_one(enforce_timeout=False)) is True
    assert sender.calls == 1 and runtime.health_snapshot().counters.delivered == 0


def test_generation_reset_after_rest_prevents_send() -> None:
    sender = RecordingSender(DeliveryResult(True, 1, 1))
    verifier_value = RecordingVerifier(reset_after=True)
    runtime = queued_runtime(sender, verifier_value)
    verifier_value.runtime = runtime
    assert run_immediate(runtime.process_one(enforce_timeout=False)) is True
    assert verifier_value.calls == 1 and sender.calls == 0


@pytest.mark.parametrize(
    "reason",
    [TrendVerifyReason.TIMEOUT, TrendVerifyReason.RATE_LIMITED, TrendVerifyReason.BANNED],
)
def test_worker_upstream_failures_are_closed(reason: TrendVerifyReason) -> None:
    sender = RecordingSender(DeliveryResult(True, 1, 1))
    runtime = queued_runtime(sender, RejectingVerifier(reason))
    assert run_immediate(runtime.process_one(enforce_timeout=False)) is True
    assert sender.calls == 0 and runtime.health_snapshot().counters.rejected == 1


def test_worker_rate_cap_drops_without_sending() -> None:
    rate_cap = RapidRateCap(limit=1)
    assert run_immediate(rate_cap.reserve()) is True
    sender = RecordingSender(DeliveryResult(True, 1, 1))
    runtime = queued_runtime(sender, RecordingVerifier(), rate_cap=rate_cap)
    assert run_immediate(runtime.process_one(enforce_timeout=False)) is True
    assert sender.calls == 0 and runtime.health_snapshot().queue_depth == 0


def test_second_worker_with_one_leased_item_returns_once_without_verifying() -> None:
    sender = RecordingSender(DeliveryResult(True, 1, 1))
    verifier_value = RecordingVerifier()
    runtime = queued_runtime(sender, verifier_value)
    lease = runtime._queue.lease()
    assert lease is not None
    assert run_immediate(runtime.process_one(enforce_timeout=False)) is False
    assert verifier_value.calls == 0 and sender.calls == 0
    runtime._queue.release(lease)


def test_periodic_arbiter_denial_is_bounded_and_resumes_after_allow() -> None:
    arbiter = ToggleArbiter()
    sender = RecordingSender(DeliveryResult(True, 1, 1))
    verifier_value = RecordingVerifier()
    runtime = queued_runtime(sender, verifier_value, arbiter=arbiter)
    assert run_immediate(runtime.process_one(enforce_timeout=False)) is False
    assert arbiter.attempts == 1 and verifier_value.calls == 0 and sender.calls == 0
    assert runtime.health_snapshot().queue_depth == 1
    arbiter.allowed = True
    assert run_immediate(runtime.process_one(enforce_timeout=False)) is True
    assert arbiter.attempts == 2 and verifier_value.calls == 1 and sender.calls == 1


def test_shadow_advances_lifecycle_without_rest_or_telegram() -> None:
    runtime = TrendRuntime(
        enabled=True,
        shadow=True,
        evaluator=evaluator,
        policy=policy(),
        verifier=NeverVerifier(),  # type: ignore[arg-type]
        sender=NeverSender(),
        arbiter=ResourceArbiter(),
        universe=lambda: frozenset({"ABCUSDT"}),
    )
    runtime.reset_generation(1)
    for index in range(74):
        assert run_immediate(runtime.on_frame(frame(index))) is TrendRuntimeReason.WARMING_UP
    assert run_immediate(runtime.on_frame(frame(74))) is None
    assert run_immediate(runtime.on_frame(frame(75))) is None
    health = runtime.health_snapshot()
    assert health.queue_depth == 0
    assert health.counters.closed_candles == 76
    assert health.counters.candidates == 2


@pytest.mark.skipif(sys.platform == "win32", reason="known Python 3.13 event-loop shutdown hang")
def test_periodic_slot_blocks_background_and_drains_it() -> None:
    async def scenario() -> None:
        arbiter = ResourceArbiter(rapid_concurrency=1)
        background_entered = asyncio.Event()
        release = asyncio.Event()

        async def background() -> None:
            async with arbiter.background_slot() as allowed:
                assert allowed
                background_entered.set()
                await release.wait()

        task = asyncio.create_task(background())
        await background_entered.wait()
        periodic_entered = asyncio.Event()

        async def periodic() -> None:
            async with arbiter.periodic_slot():
                periodic_entered.set()

        periodic_task = asyncio.create_task(periodic())
        await asyncio.sleep(0)
        assert not periodic_entered.is_set()
        release.set()
        await asyncio.wait_for(periodic_entered.wait(), 0.2)
        await asyncio.gather(task, periodic_task)
        assert arbiter.active_background == 0

    asyncio.run(scenario())
