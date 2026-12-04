from __future__ import annotations

import asyncio
import unittest
from collections.abc import Callable
from decimal import Decimal
from typing import Any, overload

from top_futures_notification_bot.binance_http import BatchDeadline
from top_futures_notification_bot.config import ConfigurationError, Settings
from top_futures_notification_bot.domain import ReasonCode
from top_futures_notification_bot.rapid_alerting import (
    RapidCoordinator,
    RapidRateCap,
    RapidSender,
    ResourceArbiter,
    render_rapid_alert,
)
from top_futures_notification_bot.rapid_detection import (
    RapidDirection,
    RapidLevel,
    RapidPendingEvent,
)
from top_futures_notification_bot.rapid_event_parser import RapidPriceObservation
from top_futures_notification_bot.rapid_queue import RapidPendingQueue
from top_futures_notification_bot.rapid_state import (
    RapidStateAction,
    RapidStateProjection,
    RapidStateStore,
    apply_reset_observation,
    project_alert,
)
from top_futures_notification_bot.rapid_verifier import (
    RapidRestVerifier,
    RapidVerificationResult,
)
from top_futures_notification_bot.service import compose_service
from top_futures_notification_bot.telegram import DeliveryResult

NOW = 1_796_342_400_000


def pending(
    symbol: str = "BTCUSDT",
    *,
    level: RapidLevel = RapidLevel.EXTREME,
    event_time_ms: int = NOW,
    direction: RapidDirection = RapidDirection.UP,
) -> RapidPendingEvent:
    current = RapidPriceObservation(symbol, event_time_ms, Decimal("120"), 1.0)
    reference = RapidPriceObservation(symbol, event_time_ms - 60_000, Decimal("100"), 1.0)
    return RapidPendingEvent(
        symbol,
        direction,
        level,
        current,
        reference,
        None,
        Decimal("20"),
        None,
        (event_time_ms - 2, event_time_ms - 1, event_time_ms),
        Decimal("20"),
    )


def book(symbol: str = "BTCUSDT", *, bid: str = "119.98", ask: str = "120.02") -> dict[str, object]:
    return {
        "symbol": symbol,
        "bidPrice": bid,
        "bidQty": "100",
        "askPrice": ask,
        "askQty": "100",
        "time": NOW,
    }


def premium(symbol: str = "BTCUSDT", *, mark: str = "120") -> dict[str, object]:
    return {
        "symbol": symbol,
        "markPrice": mark,
        "indexPrice": "120",
        "lastFundingRate": "0.0001",
        "time": NOW,
    }


class FakeSource:
    def __init__(
        self,
        *,
        books_payload: list[dict[str, object]] | None = None,
        premiums_payload: list[dict[str, object]] | None = None,
    ) -> None:
        self.book_calls = 0
        self.premium_calls = 0
        self.books_payload = books_payload or [book()]
        self.premiums_payload = premiums_payload or [premium()]

    async def books(self, *, deadline: BatchDeadline) -> list[dict[str, object]]:
        self.book_calls += 1
        await asyncio.sleep(0)
        return self.books_payload

    async def premiums(self, *, deadline: BatchDeadline) -> list[dict[str, object]]:
        self.premium_calls += 1
        await asyncio.sleep(0)
        return self.premiums_payload


class FakeSender:
    def __init__(self, success: bool = True, callback: Callable[[], None] | None = None) -> None:
        self.success = success
        self.callback = callback
        self.calls = 0

    async def send(self, parts: tuple[str, ...], *, deadline: BatchDeadline) -> DeliveryResult:
        self.calls += 1
        if self.callback is not None:
            self.callback()
        return DeliveryResult(self.success, int(self.success), len(parts))


class FakeAdmin:
    def __init__(self) -> None:
        self.failures: list[ReasonCode] = []
        self.recoveries: list[ReasonCode] = []

    async def notify(self, code: ReasonCode, detail: str) -> None:
        self.failures.append(code)

    async def recovered(self, previous: ReasonCode) -> None:
        self.recoveries.append(previous)


class RapidR3VerifierTests(unittest.IsolatedAsyncioTestCase):
    async def test_r3_ver_cache_shutdown_cancels_owned_singleflight_task(self) -> None:
        started = asyncio.Event()

        class BlockingSource:
            async def books(self, *, deadline: BatchDeadline) -> Any:
                started.set()
                await asyncio.Event().wait()

            async def premiums(self, *, deadline: BatchDeadline) -> Any:
                raise AssertionError("premium must not start")

        verifier = RapidRestVerifier(
            source=BlockingSource(),
            universe=lambda: frozenset({"BTCUSDT"}),
            now_ms=lambda: NOW,
        )
        verification = asyncio.create_task(verifier.verify(pending()))
        await started.wait()
        await verifier.shutdown(1)
        await asyncio.gather(verification, return_exceptions=True)
        names = {task.get_name() for task in asyncio.all_tasks() if not task.done()}
        self.assertNotIn("rapid-market-snapshot", names)

    async def test_r3_ver_freshness_uses_evaluation_time_exact_boundary(self) -> None:
        clock = [NOW + 15_000]
        source = FakeSource()
        verifier = RapidRestVerifier(
            source=source,
            universe=lambda: frozenset({"BTCUSDT"}),
            now_ms=lambda: clock[0],
            maximum_event_age_ms=30_000,
        )
        self.assertIsNotNone((await verifier.verify(pending())).value)
        clock[0] = NOW + 15_001
        verifier = RapidRestVerifier(
            source=FakeSource(),
            universe=lambda: frozenset({"BTCUSDT"}),
            now_ms=lambda: clock[0],
            maximum_event_age_ms=30_000,
        )
        self.assertEqual((await verifier.verify(pending())).reason, ReasonCode.RAPID_STALE_BOOK)
        clock[0] = NOW - 1
        verifier = RapidRestVerifier(
            source=FakeSource(),
            universe=lambda: frozenset({"BTCUSDT"}),
            now_ms=lambda: clock[0],
            maximum_event_age_ms=30_000,
        )
        self.assertEqual(
            (await verifier.verify(pending(event_time_ms=NOW - 2))).reason,
            ReasonCode.RAPID_STALE_BOOK,
        )

    async def test_r3_ver_singleflight_four_events_one_b05_and_b06(self) -> None:
        source = FakeSource()
        verifier = RapidRestVerifier(
            source=source, universe=lambda: frozenset({"BTCUSDT"}), now_ms=lambda: NOW
        )
        results = await asyncio.gather(*(verifier.verify(pending()) for _ in range(4)))
        self.assertTrue(all(result.value is not None for result in results))
        self.assertEqual((source.book_calls, source.premium_calls), (1, 1))

    async def test_r3_ver_fail_closed_boundaries(self) -> None:
        source = FakeSource()
        verifier = RapidRestVerifier(
            source=source, universe=lambda: frozenset({"BTCUSDT"}), now_ms=lambda: NOW
        )
        self.assertIsNotNone((await verifier.verify(pending())).value)
        source = FakeSource(books_payload=[book(bid="100", ask="101")])
        verifier = RapidRestVerifier(
            source=source, universe=lambda: frozenset({"BTCUSDT"}), now_ms=lambda: NOW
        )
        self.assertEqual(
            (await verifier.verify(pending())).reason, ReasonCode.RAPID_SPREAD_TOO_WIDE
        )
        source = FakeSource(premiums_payload=[premium(mark="117")])
        verifier = RapidRestVerifier(
            source=source, universe=lambda: frozenset({"BTCUSDT"}), now_ms=lambda: NOW
        )
        self.assertEqual(
            (await verifier.verify(pending())).reason,
            ReasonCode.RAPID_LAST_MARK_DIVERGENCE,
        )

    async def test_r3_ver_exact_decimal_gate_boundaries(self) -> None:
        for bps, accepted in (("4.99", True), ("5", True), ("5.01", False)):
            bid = Decimal("120")
            ask = bid * (Decimal("20000") + Decimal(bps)) / (Decimal("20000") - Decimal(bps))
            source = FakeSource(books_payload=[book(bid=str(bid), ask=str(ask))])
            result = await RapidRestVerifier(
                source=source,
                universe=lambda: frozenset({"BTCUSDT"}),
                now_ms=lambda: NOW,
            ).verify(pending())
            self.assertEqual(result.value is not None, accepted)
        for notional, accepted in (
            ("9999.99", False),
            ("10000", True),
            ("10000.01", True),
        ):
            quantity = Decimal(notional) / Decimal("119.98")
            raw = book()
            raw["bidQty"] = str(quantity)
            raw["askQty"] = str(quantity)
            source = FakeSource(books_payload=[raw])
            result = await RapidRestVerifier(
                source=source,
                universe=lambda: frozenset({"BTCUSDT"}),
                now_ms=lambda: NOW,
            ).verify(pending())
            self.assertEqual(result.value is not None, accepted)
        for deviation, accepted in (("1.999", True), ("2", True), ("2.001", False)):
            mark = Decimal("120") / (Decimal("1") + Decimal(deviation) / Decimal("100"))
            source = FakeSource(premiums_payload=[premium(mark=str(mark))])
            result = await RapidRestVerifier(
                source=source,
                universe=lambda: frozenset({"BTCUSDT"}),
                now_ms=lambda: NOW,
            ).verify(pending())
            self.assertEqual(result.value is not None, accepted)

    async def test_r3_arb_periodic_has_priority_and_cancellation_releases(self) -> None:
        arbiter = ResourceArbiter(rapid_concurrency=1)
        await arbiter.set_periodic(True)
        entered = asyncio.Event()

        async def wait_slot() -> None:
            async with arbiter.rapid_slot() as acquired:
                self.assertTrue(acquired)
                entered.set()

        task = asyncio.create_task(wait_slot())
        await asyncio.sleep(0)
        self.assertFalse(entered.is_set())
        await arbiter.set_periodic(False)
        await task
        self.assertEqual(arbiter.active_rapid, 0)

    async def test_r3_tg_global_cap_is_atomic_and_boundary_expires(self) -> None:
        clock = [0.0]
        cap = RapidRateCap(monotonic=lambda: clock[0])
        results = await asyncio.gather(*(cap.reserve() for _ in range(7)))
        self.assertEqual(results.count(True), 6)
        clock[0] = 60.0
        self.assertTrue(await cap.reserve())


class RapidR3CoordinatorTests(unittest.IsolatedAsyncioTestCase):
    @overload
    async def make_coordinator(
        self, *, dry_run: bool = False, sender: None = None
    ) -> tuple[RapidCoordinator, RapidStateStore, FakeSender]: ...

    @overload
    async def make_coordinator(
        self, *, dry_run: bool = False, sender: RapidSender
    ) -> tuple[RapidCoordinator, RapidStateStore, RapidSender]: ...

    async def make_coordinator(
        self, *, dry_run: bool = False, sender: RapidSender | None = None
    ) -> tuple[RapidCoordinator, RapidStateStore, RapidSender]:
        queue = RapidPendingQueue()
        queue.offer(pending())
        verifier = RapidRestVerifier(
            source=FakeSource(), universe=lambda: frozenset({"BTCUSDT"}), now_ms=lambda: NOW
        )
        state = RapidStateStore()
        sender = sender or FakeSender()
        coordinator = RapidCoordinator(
            enabled=True,
            dry_run=dry_run,
            queue=queue,
            verifier=verifier,
            sender=sender,
            state=state,
            arbiter=ResourceArbiter(),
            rate_cap=RapidRateCap(),
            now_ms=lambda: NOW,
        )
        return coordinator, state, sender

    async def test_r3_admin_failure_then_single_recovery(self) -> None:
        admin = FakeAdmin()
        coordinator, _, _ = await self.make_coordinator(sender=FakeSender(False))
        coordinator.admin = admin
        self.assertEqual(await coordinator.process_one(), ReasonCode.RAPID_TELEGRAM_FAILED)
        self.assertEqual(admin.failures, [ReasonCode.RAPID_TELEGRAM_FAILED])
        coordinator.sender = FakeSender(True)
        coordinator.queue.offer(pending())
        self.assertIsNone(await coordinator.process_one())
        self.assertEqual(admin.recoveries, [ReasonCode.RAPID_TELEGRAM_FAILED])

    async def test_r3_arb_hung_telegram_does_not_hold_periodic_slot(self) -> None:
        started, release = asyncio.Event(), asyncio.Event()

        class BlockingSender:
            async def send(
                self, parts: tuple[str, ...], *, deadline: BatchDeadline
            ) -> DeliveryResult:
                started.set()
                await release.wait()
                return DeliveryResult(True, len(parts), len(parts))

        coordinator, _, _ = await self.make_coordinator(sender=BlockingSender())
        processing = asyncio.create_task(coordinator.process_one())
        await started.wait()
        acquired = False
        async with coordinator.arbiter.periodic_slot():
            acquired = True
        self.assertTrue(acquired)
        release.set()
        self.assertIsNone(await processing)

    async def test_r3_arb_budget_pause_releases_stale_lease_without_poison(self) -> None:
        coordinator, _, _ = await self.make_coordinator()

        async def lose_budget() -> bool:
            coordinator.queue.offer(pending(event_time_ms=NOW + 1))
            return False

        coordinator.arbiter = ResourceArbiter(rapid_budget_allowed=lose_budget)
        self.assertEqual(await coordinator.process_one(), ReasonCode.RAPID_RATE_LIMITED)
        current = coordinator.queue.lease()
        assert current is not None
        self.assertGreater(current.version, 1)
        self.assertTrue(coordinator.queue.complete(current))
        self.assertEqual(coordinator.queue.depth, 0)

    async def test_rm_g05_success_commits_and_failure_does_not(self) -> None:
        coordinator, state, _ = await self.make_coordinator()
        self.assertIsNone(await coordinator.process_one())
        self.assertEqual(state.snapshot().version, 1)
        coordinator, state, _ = await self.make_coordinator(sender=FakeSender(False))
        self.assertEqual(await coordinator.process_one(), ReasonCode.RAPID_TELEGRAM_FAILED)
        self.assertEqual(state.snapshot().version, 0)

    async def test_r3_e2e_send_reset_rearm_and_send_again(self) -> None:
        for direction in (RapidDirection.UP, RapidDirection.DOWN):
            coordinator, state, sender = await self.make_coordinator()
            coordinator.queue.invalidate_all()
            coordinator.queue.offer(pending(direction=direction))
            self.assertIsNone(await coordinator.process_one())
            self.assertEqual(sender.calls, 1)
            self.assertTrue(
                apply_reset_observation(
                    state,
                    symbol="BTCUSDT",
                    observed_abs_return=Decimal("6.9"),
                    now_ms=NOW + 1,
                )
            )
            self.assertTrue(
                apply_reset_observation(
                    state,
                    symbol="BTCUSDT",
                    observed_abs_return=Decimal("8"),
                    now_ms=NOW + 300_000,
                )
            )
            coordinator.queue.offer(pending(direction=direction))
            self.assertIsNone(await coordinator.process_one())
            self.assertEqual(sender.calls, 2)

    async def test_rm_g08_dry_run_has_no_send_or_committed_state(self) -> None:
        coordinator, state, sender = await self.make_coordinator(dry_run=True)
        self.assertIsNone(await coordinator.process_one())
        self.assertEqual(sender.calls, 0)
        self.assertEqual(state.snapshot().version, 0)

    async def test_r3_sta_coalesce_during_send_commits_actual_sent_claim(self) -> None:
        coordinator, state, _ = await self.make_coordinator()
        replacement = pending(event_time_ms=NOW + 1)

        def offer_replacement() -> None:
            coordinator.queue.offer(replacement)

        coordinator.sender = FakeSender(callback=offer_replacement)
        self.assertIsNone(await coordinator.process_one())
        snapshot = state.snapshot()
        committed = snapshot.states[("BTCUSDT", RapidDirection.UP)]
        self.assertIs(committed.sent_level, RapidLevel.EXTREME)
        self.assertEqual(coordinator.queue.depth, 1)

    async def test_r3_sta_extreme_then_critical_is_single_upgrade(self) -> None:
        coordinator, state, sender = await self.make_coordinator()
        self.assertIsNone(await coordinator.process_one())
        coordinator.queue.offer(pending(level=RapidLevel.CRITICAL))
        self.assertIsNone(await coordinator.process_one())
        self.assertEqual(sender.calls, 2)
        self.assertIs(
            state.snapshot().states[("BTCUSDT", RapidDirection.UP)].sent_level,
            RapidLevel.CRITICAL,
        )

    async def test_r3_iso_disabled_never_leases_or_calls_network(self) -> None:
        coordinator, state, sender = await self.make_coordinator()
        coordinator.enabled = False
        self.assertIsNone(await coordinator.process_one())
        self.assertEqual((sender.calls, state.snapshot().version), (0, 0))


class RapidR3RendererTests(unittest.TestCase):
    def test_r3_state_reset_before_after_cooldown_rearms_both_directions(self) -> None:
        store = RapidStateStore()
        for direction in (RapidDirection.UP, RapidDirection.DOWN):
            event = pending(direction=direction)
            snapshot = store.snapshot()
            self.assertTrue(
                store.commit(
                    project_alert(
                        snapshot.states,
                        event,
                        sent_time_ms=NOW,
                        cooldown_ms=300_000,
                        base_version=snapshot.version,
                    )
                )
            )
        self.assertTrue(
            apply_reset_observation(
                store,
                symbol="BTCUSDT",
                observed_abs_return=Decimal("6.999"),
                now_ms=NOW + 1,
            )
        )
        self.assertEqual(len(store.snapshot().states), 2)
        self.assertTrue(all(item.reset_seen for item in store.snapshot().states.values()))
        self.assertTrue(
            apply_reset_observation(
                store,
                symbol="BTCUSDT",
                observed_abs_return=Decimal("7"),
                now_ms=NOW + 300_000,
            )
        )
        self.assertEqual(store.snapshot().states, {})
        snapshot = store.snapshot()
        rearmed = project_alert(
            snapshot.states,
            pending(),
            sent_time_ms=NOW + 300_001,
            cooldown_ms=300_000,
            base_version=snapshot.version,
        )
        self.assertIs(rearmed.action, RapidStateAction.SEND_NEW)
        self.assertTrue(store.commit(rearmed))

    def test_r3_state_reset_retries_cas_deterministically(self) -> None:
        class ContendedStore(RapidStateStore):
            failures = 0

            def commit(self, projection: RapidStateProjection) -> bool:
                if self.failures:
                    self.failures -= 1
                    return False
                return super().commit(projection)

        store = ContendedStore()
        snapshot = store.snapshot()
        self.assertTrue(
            store.commit(
                project_alert(
                    snapshot.states,
                    pending(),
                    sent_time_ms=NOW,
                    cooldown_ms=300_000,
                    base_version=snapshot.version,
                )
            )
        )
        store.failures = 1
        self.assertTrue(
            apply_reset_observation(
                store,
                symbol="BTCUSDT",
                observed_abs_return=Decimal("1"),
                now_ms=NOW + 1,
            )
        )
        self.assertTrue(next(iter(store.snapshot().states.values())).reset_seen)

    def test_r3_queue_release_preserves_lease_version_and_depth(self) -> None:
        queue = RapidPendingQueue()
        queue.offer(pending())
        lease = queue.lease()
        assert lease is not None
        self.assertTrue(queue.release(lease))
        self.assertEqual(queue.depth, 1)
        again = queue.lease()
        assert again is not None
        self.assertEqual((again.key, again.version), (lease.key, lease.version))

    def test_r3_queue_stale_release_retires_v1_and_preserves_v2(self) -> None:
        queue = RapidPendingQueue()
        queue.offer(pending())
        old = queue.lease()
        assert old is not None
        queue.offer(pending(event_time_ms=NOW + 1))
        self.assertTrue(queue.release(old))
        current = queue.lease()
        assert current is not None
        self.assertGreater(current.version, old.version)
        self.assertTrue(queue.complete(current))
        self.assertEqual(queue.depth, 0)

    def test_r3_generation_reset_invalidates_pending_and_leased(self) -> None:
        queue = RapidPendingQueue()
        queue.offer(pending("BTCUSDT"))
        queue.offer(pending("ETHUSDT"))
        self.assertIsNotNone(queue.lease())
        queue.invalidate_all()
        self.assertEqual(queue.depth, 0)
        self.assertIsNone(queue.lease())

    def test_r3_cfg_defaults_and_invalid_limits_fail_closed(self) -> None:
        settings = Settings.from_env({})
        self.assertFalse(settings.rapid_move_enabled)
        self.assertEqual(settings.rapid_verification_concurrency, 4)
        self.assertEqual(settings.rapid_telegram_max_alerts_per_minute, 6)
        for key in (
            "RAPID_MOVE_VERIFICATION_CONCURRENCY",
            "RAPID_MOVE_PENDING_QUEUE_CAPACITY",
            "RAPID_MOVE_TELEGRAM_MAX_ALERTS_PER_MINUTE",
        ):
            with self.assertRaises(ConfigurationError):
                Settings.from_env({key: "0"})
        for key, accepted, rejected in (
            ("RAPID_MOVE_VERIFICATION_CONCURRENCY", "4", "5"),
            ("RAPID_MOVE_PENDING_QUEUE_CAPACITY", "100", "101"),
            ("RAPID_MOVE_TELEGRAM_MAX_ALERTS_PER_MINUTE", "6", "7"),
        ):
            Settings.from_env({key: accepted})
            with self.assertRaises(ConfigurationError):
                Settings.from_env({key: rejected})

    def test_r3_iso_disabled_composition_creates_no_rapid_runtime(self) -> None:
        service = compose_service(Settings())
        self.assertIsNone(service.rapid_ws)
        self.assertIsNone(service.rapid_coordinator)

    def test_rm_g06_neutral_required_fields_and_no_slow_data(self) -> None:
        async def verify() -> RapidVerificationResult:
            verifier = RapidRestVerifier(
                source=FakeSource(),
                universe=lambda: frozenset({"BTCUSDT"}),
                now_ms=lambda: NOW,
            )
            return await verifier.verify(pending())

        result = asyncio.run(verify())
        assert result.value is not None
        rendered = "".join(render_rapid_alert(result.value, now_ms=NOW))
        for field in ("BTCUSDT", "Return 60s", "Last:", "Mark:", "Spread:", "Top book:"):
            self.assertIn(field, rendered)
        for forbidden in ("LONG", "SHORT", "BUY", "SELL", "Funding", "Open Interest"):
            self.assertNotIn(forbidden, rendered)
