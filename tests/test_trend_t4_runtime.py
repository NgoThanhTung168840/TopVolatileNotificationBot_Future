from __future__ import annotations

import asyncio

import pytest

from top_futures_notification_bot.config import ConfigurationError, Settings
from top_futures_notification_bot.rapid_alerting import ResourceArbiter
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
    assert asyncio.run(runtime.on_frame(frame(0))) is None
    health = runtime.health_snapshot()
    assert not health.running and health.counters.closed_candles == 0


def test_composition_fails_closed_without_frozen_t2_evaluator() -> None:
    with pytest.raises(ConfigurationError, match="current T2 is NO_GO"):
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


def test_production_composition_rejects_lifecycle_only_artifact_contract() -> None:
    with pytest.raises(ConfigurationError, match="until T2 serializes an approved scorer"):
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


def test_shadow_advances_lifecycle_without_rest_or_telegram() -> None:
    async def scenario() -> None:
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
            assert await runtime.on_frame(frame(index)) is TrendRuntimeReason.WARMING_UP
        assert await runtime.on_frame(frame(74)) is None
        assert await runtime.on_frame(frame(75)) is None
        health = runtime.health_snapshot()
        assert health.queue_depth == 0
        assert health.counters.closed_candles == 76
        assert health.counters.candidates == 2
        await runtime.start()
        assert runtime.health_snapshot().running
        await runtime.shutdown(0.2)
        assert not runtime.health_snapshot().running

    asyncio.run(scenario())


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
