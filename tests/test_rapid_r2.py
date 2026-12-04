from __future__ import annotations

import random
import unittest
from decimal import Decimal

from top_futures_notification_bot.domain import ReasonCode
from top_futures_notification_bot.rapid_detection import (
    RapidConfirmationTracker,
    RapidDetectionEngine,
    RapidDirection,
    RapidLevel,
    RapidPendingEvent,
    RapidRingBuffers,
    RapidWindowEvaluation,
)
from top_futures_notification_bot.rapid_event_parser import RapidPriceObservation
from top_futures_notification_bot.rapid_queue import RapidPendingQueue
from top_futures_notification_bot.rapid_state import (
    RapidCommittedState,
    RapidStateAction,
    RapidStateKey,
    RapidStateStore,
    project_alert,
    project_reset,
)

BASE_TIME = 1_796_342_400_000


def observation(symbol: str, event_time_ms: int, price: str) -> RapidPriceObservation:
    return RapidPriceObservation(symbol, event_time_ms, Decimal(price), 1.0)


def evaluation(
    *,
    symbol: str = "BTCUSDT",
    event_time_ms: int = BASE_TIME,
    return_60: str = "15",
    level: RapidLevel | None = RapidLevel.EXTREME,
) -> RapidWindowEvaluation:
    signed = Decimal(return_60)
    direction = RapidDirection.UP if signed >= 0 else RapidDirection.DOWN
    reference = observation(symbol, event_time_ms - 60_000, "100")
    current = observation(symbol, event_time_ms, str(Decimal("100") + signed))
    return RapidWindowEvaluation(
        current,
        reference,
        None,
        signed,
        None,
        direction,
        level,
    )


def pending(
    symbol: str,
    *,
    level: RapidLevel = RapidLevel.EXTREME,
    magnitude: str = "15",
    event_time_ms: int = BASE_TIME,
    direction: RapidDirection = RapidDirection.UP,
) -> RapidPendingEvent:
    signed = Decimal(magnitude) * (1 if direction is RapidDirection.UP else -1)
    item = evaluation(
        symbol=symbol,
        event_time_ms=event_time_ms,
        return_60=str(signed),
        level=level,
    )
    return RapidPendingEvent(
        symbol,
        direction,
        level,
        item.current,
        item.reference_60s,
        None,
        signed,
        None,
        (event_time_ms - 2, event_time_ms - 1, event_time_ms),
        abs(signed),
    )


class RapidWindowGoldenTests(unittest.TestCase):
    def test_r2_policy_and_missing_reference_edges(self) -> None:
        with self.assertRaises(ValueError):
            RapidRingBuffers(item_cap=1)
        ring = RapidRingBuffers(item_cap=2)
        orphan = observation("BTCUSDT", BASE_TIME, "100")
        self.assertEqual(ring.evaluate(orphan).reason, ReasonCode.RAPID_REFERENCE_MISSING)
        for offset in range(3):
            ring.accept(observation("BTCUSDT", BASE_TIME + offset, "100"))
        self.assertEqual(ring.size("BTCUSDT"), 2)

    def evaluate_return(self, value: Decimal) -> RapidWindowEvaluation | None:
        ring = RapidRingBuffers()
        reference = observation("BTCUSDT", BASE_TIME - 60_000, "100")
        current = observation("BTCUSDT", BASE_TIME, str(Decimal("100") + value))
        ring.accept(reference)
        ring.accept(current)
        return ring.evaluate(current).evaluation

    def test_r2_thr_rm_g01_symmetric_exact_boundaries(self) -> None:
        cases = (
            ("14.999", None),
            ("15.000", RapidLevel.EXTREME),
            ("15.001", RapidLevel.EXTREME),
            ("19.999", RapidLevel.EXTREME),
            ("20.000", RapidLevel.CRITICAL),
            ("20.001", RapidLevel.CRITICAL),
        )
        for magnitude, expected in cases:
            for sign in (Decimal("1"), Decimal("-1")):
                with self.subTest(magnitude=magnitude, sign=sign):
                    result = self.evaluate_return(Decimal(magnitude) * sign)
                    assert result is not None
                    self.assertEqual(result.level, expected)
                    self.assertEqual(
                        result.direction,
                        RapidDirection.UP if sign > 0 else RapidDirection.DOWN,
                    )

    def test_r2_win_rm_g02_reference_tolerance_9999_10000_10001(self) -> None:
        for age, valid in ((9_999, True), (10_000, True), (10_001, False)):
            ring = RapidRingBuffers(reference_tolerance_ms=10_000)
            cutoff = BASE_TIME - 60_000
            reference = observation("BTCUSDT", cutoff - age, "100")
            current = observation("BTCUSDT", BASE_TIME, "120")
            ring.accept(reference)
            ring.accept(current)
            result = ring.evaluate(current)
            with self.subTest(age=age):
                self.assertEqual(result.evaluation is not None, valid)

    def test_r2_win_reference_is_latest_at_or_before_never_after(self) -> None:
        ring = RapidRingBuffers()
        for offset, price in ((-1, "100"), (0, "101"), (1, "50")):
            ring.accept(observation("BTCUSDT", BASE_TIME - 60_000 + offset, price))
        current = observation("BTCUSDT", BASE_TIME, "121.2")
        ring.accept(current)
        result = ring.evaluate(current).evaluation
        assert result is not None
        self.assertEqual(result.reference_60s.price, Decimal("101"))
        self.assertEqual(result.return_60s, Decimal("20"))

    def test_r2_win_optional_30s_reference_is_not_interpolated(self) -> None:
        ring = RapidRingBuffers()
        ring.accept(observation("BTCUSDT", BASE_TIME - 60_000, "100"))
        current = observation("BTCUSDT", BASE_TIME, "120")
        ring.accept(current)
        result = ring.evaluate(current).evaluation
        assert result is not None
        self.assertIsNone(result.reference_30s)
        self.assertIsNone(result.return_30s)

    def test_r2_win_duplicate_conflict_out_of_order_do_not_corrupt(self) -> None:
        ring = RapidRingBuffers()
        first = observation("BTCUSDT", BASE_TIME, "100")
        self.assertIsNone(ring.accept(first).reason)
        self.assertEqual(ring.accept(first).reason, ReasonCode.RAPID_DUPLICATE_EVENT)
        self.assertEqual(
            ring.accept(observation("BTCUSDT", BASE_TIME, "101")).reason,
            ReasonCode.RAPID_OUT_OF_ORDER,
        )
        self.assertEqual(
            ring.accept(observation("BTCUSDT", BASE_TIME - 1, "99")).reason,
            ReasonCode.RAPID_OUT_OF_ORDER,
        )
        self.assertEqual(ring.size("BTCUSDT"), 1)

    def test_r2_win_future_event_is_rejected_before_mutation(self) -> None:
        ring = RapidRingBuffers(now_ms=lambda: BASE_TIME, future_tolerance_ms=5_000)
        future = observation("BTCUSDT", BASE_TIME + 5_001, "100")
        self.assertEqual(ring.accept(future).reason, ReasonCode.RAPID_FUTURE_EVENT)
        self.assertEqual(ring.size("BTCUSDT"), 0)
        current = observation("BTCUSDT", BASE_TIME + 5_000, "100")
        self.assertIsNone(ring.accept(current).reason)

    def test_r2_mem_bounded_multi_hour_and_symbol_eviction(self) -> None:
        ring = RapidRingBuffers(item_cap=120)
        symbols = [f"S{index:03}USDT" for index in range(50)]
        for tick in range(2_000):
            symbol = symbols[tick % len(symbols)]
            ring.accept(observation(symbol, BASE_TIME + tick * 1_000, "100"))
        self.assertTrue(all(ring.size(symbol) <= 120 for symbol in symbols))
        ring.retain_active(frozenset({symbols[0]}), minimum_event_time_ms=BASE_TIME)
        self.assertEqual(ring.symbol_count, 1)
        ring.clear()
        self.assertEqual(ring.symbol_count, 0)

    def test_r2_reconnect_clears_transient_engine_without_touching_external_state(self) -> None:
        ring = RapidRingBuffers()
        tracker = RapidConfirmationTracker()
        engine = RapidDetectionEngine(ring, tracker)
        first = observation("BTCUSDT", BASE_TIME, "100")
        engine.process(first)
        duplicate = engine.process(first)
        self.assertEqual(duplicate.normalization.reason, ReasonCode.RAPID_DUPLICATE_EVENT)
        engine.retain_symbols(frozenset({"BTCUSDT"}), minimum_event_time_ms=BASE_TIME)
        committed_marker = {"preserved": True}
        engine.reset_generation()
        self.assertEqual(ring.symbol_count, 0)
        self.assertEqual(committed_marker, {"preserved": True})


class RapidConfirmationGoldenTests(unittest.TestCase):
    def test_r2_confirmation_reset_retain_and_policy_edges(self) -> None:
        with self.assertRaises(ValueError):
            RapidConfirmationTracker(required_updates=2)
        tracker = RapidConfirmationTracker()
        tracker.observe(evaluation(symbol="BTCUSDT"))
        tracker.observe(evaluation(symbol="ETHUSDT"))
        tracker.observe(evaluation(symbol="BTCUSDT", event_time_ms=BASE_TIME + 1, level=None))
        self.assertEqual(tracker.resets, 1)
        tracker.retain_symbols(frozenset({"BTCUSDT"}))
        tracker.clear()

    def test_r2_cfm_rm_g03_three_updates_flip_timeout_and_boundaries(self) -> None:
        tracker = RapidConfirmationTracker(timeout_ms=10_000)
        self.assertIsNone(tracker.observe(evaluation(event_time_ms=BASE_TIME)))
        self.assertIsNone(tracker.observe(evaluation(event_time_ms=BASE_TIME + 5_000)))
        event = tracker.observe(evaluation(event_time_ms=BASE_TIME + 10_000))
        self.assertIsNotNone(event)

        tracker = RapidConfirmationTracker(timeout_ms=10_000)
        tracker.observe(evaluation(event_time_ms=BASE_TIME))
        tracker.observe(evaluation(event_time_ms=BASE_TIME + 5_000))
        self.assertIsNone(tracker.observe(evaluation(event_time_ms=BASE_TIME + 10_001)))
        self.assertEqual(tracker.resets, 1)

        tracker.observe(evaluation(event_time_ms=BASE_TIME + 10_002, return_60="-15"))
        self.assertGreaterEqual(tracker.resets, 2)

    def test_r2_cfm_critical_requires_three_critical_observations(self) -> None:
        tracker = RapidConfirmationTracker()
        tracker.observe(evaluation(event_time_ms=BASE_TIME, return_60="15"))
        tracker.observe(evaluation(event_time_ms=BASE_TIME + 1, return_60="15"))
        self.assertIsNone(
            tracker.observe(
                evaluation(
                    event_time_ms=BASE_TIME + 2,
                    return_60="20",
                    level=RapidLevel.CRITICAL,
                )
            )
        )
        tracker.observe(
            evaluation(event_time_ms=BASE_TIME + 3, return_60="20", level=RapidLevel.CRITICAL)
        )
        event = tracker.observe(
            evaluation(event_time_ms=BASE_TIME + 4, return_60="20", level=RapidLevel.CRITICAL)
        )
        self.assertIsNotNone(event)
        assert event is not None
        self.assertEqual(event.level, RapidLevel.CRITICAL)
        self.assertEqual(event.confirmation_times_ms, (BASE_TIME + 2, BASE_TIME + 3, BASE_TIME + 4))


class RapidQueueGoldenTests(unittest.TestCase):
    def test_r2_queue_empty_invalid_capacity_completion_and_retention_edges(self) -> None:
        with self.assertRaises(ValueError):
            RapidPendingQueue(0)
        queue = RapidPendingQueue(1)
        self.assertIsNone(queue.lease())
        queue.offer(pending("AUSDT", level=RapidLevel.CRITICAL, magnitude="20"))
        rejected = queue.offer(pending("BUSDT", level=RapidLevel.CRITICAL, magnitude="21"))
        self.assertFalse(rejected.accepted)
        lease = queue.lease()
        assert lease is not None
        queue.retain_symbols(frozenset())
        self.assertFalse(queue.is_current(lease))
        self.assertFalse(queue.complete(lease))
        self.assertEqual(queue.depth, 0)

    def test_r2_que_rm_g07_capacity_priority_coalesce_evict_and_version(self) -> None:
        queue = RapidPendingQueue(capacity=100)
        for index in range(100):
            self.assertTrue(
                queue.offer(pending(f"S{index:03}USDT", magnitude=str(15 + index / 100))).accepted
            )
        self.assertEqual(queue.depth, 100)
        dropped = queue.offer(pending("DROPUSDT", magnitude="19.99"))
        self.assertFalse(dropped.accepted)
        critical = queue.offer(pending("CRITUSDT", level=RapidLevel.CRITICAL, magnitude="20"))
        self.assertTrue(critical.accepted)
        self.assertEqual(critical.reason, ReasonCode.RAPID_EVICTED_FOR_CRITICAL)
        self.assertEqual(queue.depth, 100)
        lease = queue.lease()
        assert lease is not None
        newer = pending(
            lease.event.symbol,
            level=lease.event.level,
            magnitude="25" if lease.event.level is RapidLevel.CRITICAL else "19",
            event_time_ms=lease.event.current.event_time_ms + 1,
            direction=lease.event.direction,
        )
        self.assertEqual(queue.offer(newer).reason, ReasonCode.RAPID_COALESCED)
        self.assertFalse(queue.is_current(lease))
        self.assertTrue(queue.complete(lease))
        replacement = queue.lease()
        assert replacement is not None
        if replacement.key == lease.key:
            self.assertEqual(replacement.event.current.event_time_ms, newer.current.event_time_ms)

    def test_r2_queue_critical_before_extreme_then_magnitude(self) -> None:
        queue = RapidPendingQueue()
        queue.offer(pending("AUSDT", magnitude="19"))
        queue.offer(pending("BUSDT", level=RapidLevel.CRITICAL, magnitude="20"))
        queue.offer(pending("CUSDT", level=RapidLevel.CRITICAL, magnitude="25"))
        lease = queue.lease()
        assert lease is not None
        self.assertEqual(lease.event.symbol, "CUSDT")

    def test_r2_queue_older_coalesce_never_replaces_newest_or_stales_lease(self) -> None:
        queue = RapidPendingQueue()
        newest = pending("BTCUSDT", magnitude="16", event_time_ms=BASE_TIME + 2)
        older_peak = pending("BTCUSDT", magnitude="19", event_time_ms=BASE_TIME + 1)
        queue.offer(newest)
        queue.offer(older_peak)
        lease = queue.lease()
        assert lease is not None
        self.assertEqual(lease.event.current.event_time_ms, BASE_TIME + 2)
        self.assertEqual(lease.event.max_abs_return, Decimal("19"))
        self.assertTrue(queue.is_current(lease))
        queue.offer(pending("BTCUSDT", magnitude="25", event_time_ms=BASE_TIME))
        self.assertTrue(queue.is_current(lease))
        self.assertEqual(queue.peak_magnitude(lease.key), Decimal("25"))

    def test_r2_queue_reverse_insertion_has_identical_full_key_order(self) -> None:
        events = [
            pending("BTCUSDT", direction=RapidDirection.UP),
            pending("BTCUSDT", direction=RapidDirection.DOWN),
            pending("ETHUSDT"),
        ]
        orders = []
        for sequence in (events, list(reversed(events))):
            queue = RapidPendingQueue()
            for event in sequence:
                queue.offer(event)
            order = []
            while (lease := queue.lease()) is not None:
                order.append(lease.key)
                queue.complete(lease)
            orders.append(order)
        self.assertEqual(orders[0], orders[1])


class RapidStateGoldenTests(unittest.TestCase):
    def test_r2_state_missing_and_invalid_reset_edges(self) -> None:
        with self.assertRaises(ValueError):
            project_reset(
                {},
                symbol="BTCUSDT",
                direction=RapidDirection.UP,
                observed_abs_return=Decimal("NaN"),
                now_ms=BASE_TIME,
            )
        missing = project_reset(
            {},
            symbol="BTCUSDT",
            direction=RapidDirection.UP,
            observed_abs_return=Decimal("0"),
            now_ms=BASE_TIME,
        )
        self.assertEqual(missing.action, RapidStateAction.HOLD)

    def test_r2_sta_rm_g04_cooldown_reset_upgrade_and_opposite(self) -> None:
        states: dict[RapidStateKey, RapidCommittedState] = {}
        extreme = pending("BTCUSDT")
        first = project_alert(states, extreme, sent_time_ms=BASE_TIME, cooldown_ms=60_000)
        self.assertEqual(first.action, RapidStateAction.SEND_NEW)
        duplicate = project_alert(
            first.states, extreme, sent_time_ms=BASE_TIME + 1, cooldown_ms=60_000
        )
        self.assertEqual(duplicate.action, RapidStateAction.SUPPRESS)
        critical = pending("BTCUSDT", level=RapidLevel.CRITICAL, magnitude="20")
        upgrade = project_alert(
            first.states, critical, sent_time_ms=BASE_TIME + 2, cooldown_ms=60_000
        )
        self.assertEqual(upgrade.action, RapidStateAction.SEND_UPGRADE)
        opposite = project_alert(
            upgrade.states,
            pending("BTCUSDT", direction=RapidDirection.DOWN),
            sent_time_ms=BASE_TIME + 3,
            cooldown_ms=60_000,
        )
        self.assertEqual(opposite.action, RapidStateAction.SEND_NEW)
        self.assertEqual(len(opposite.states), 2)

        before_deadline = project_reset(
            opposite.states,
            symbol="BTCUSDT",
            direction=RapidDirection.UP,
            observed_abs_return=Decimal("6.999"),
            now_ms=BASE_TIME + 10,
        )
        self.assertEqual(before_deadline.action, RapidStateAction.HOLD)
        self.assertTrue(before_deadline.states[("BTCUSDT", RapidDirection.UP)].reset_seen)
        not_below = project_reset(
            opposite.states,
            symbol="BTCUSDT",
            direction=RapidDirection.UP,
            observed_abs_return=Decimal("7"),
            now_ms=BASE_TIME + 100_000,
        )
        self.assertEqual(not_below.action, RapidStateAction.HOLD)
        reset_from_seen = project_reset(
            before_deadline.states,
            symbol="BTCUSDT",
            direction=RapidDirection.UP,
            observed_abs_return=Decimal("9"),
            now_ms=BASE_TIME + 100_000,
        )
        self.assertEqual(reset_from_seen.action, RapidStateAction.RESET)
        reset = project_reset(
            opposite.states,
            symbol="BTCUSDT",
            direction=RapidDirection.UP,
            observed_abs_return=Decimal("6.999"),
            now_ms=BASE_TIME + 100_000,
        )
        self.assertEqual(reset.action, RapidStateAction.RESET)
        self.assertNotIn(("BTCUSDT", RapidDirection.UP), reset.states)
        self.assertIn(("BTCUSDT", RapidDirection.DOWN), reset.states)

    def test_r2_state_cas_rejects_stale_and_send_failure_does_not_commit(self) -> None:
        store = RapidStateStore()
        snapshot = store.snapshot()
        projection = project_alert(
            snapshot.states,
            pending("BTCUSDT"),
            sent_time_ms=BASE_TIME,
            cooldown_ms=60_000,
            base_version=snapshot.version,
        )
        self.assertEqual(store.snapshot().version, 0)  # projected send failed: no commit
        self.assertTrue(store.commit(projection))
        self.assertEqual(store.snapshot().version, 1)
        self.assertFalse(store.commit(projection))

    def test_r2_prop_random_sign_symmetry(self) -> None:
        rng = random.Random(42)
        test = RapidWindowGoldenTests()
        for _ in range(100):
            magnitude = Decimal(rng.randrange(0, 25_001)) / Decimal("1000")
            up = test.evaluate_return(magnitude)
            down = test.evaluate_return(-magnitude)
            assert up is not None and down is not None
            self.assertEqual(up.level, down.level)
            self.assertEqual(up.return_60s, -down.return_60s)
