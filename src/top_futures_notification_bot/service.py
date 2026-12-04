"""Production composition and lifecycle for the scheduled public-market service."""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Any

from .admin import AdminRecovery
from .binance_http import BinanceHttpClient, HttpxTransport, IpBanCircuit
from .config import ConfigurationError, Settings
from .logging_utils import add_rotating_file_handler, configure_logging
from .orchestration import AdminPort, BatchOrchestrator, DeliveryPort, PipelinePort
from .pipeline_adapter import ConcretePipelineAdapter, PipelinePolicy, ProductionPipelineSources
from .rapid_alerting import (
    RapidCoordinator,
    RapidRateCap,
    ResourceArbiter,
    SerializedSender,
)
from .rapid_detection import RapidConfirmationTracker, RapidDetectionEngine, RapidRingBuffers
from .rapid_queue import RapidPendingQueue
from .rapid_state import RapidStateStore, apply_reset_observation
from .rapid_verifier import ProductionRapidVerificationSource, RapidRestVerifier
from .renderer import AlertRedactionContext
from .scheduler import Scheduler
from .state import ReportState
from .telegram import AdminAlertCooldown, HttpxTelegramTransport, TelegramSender
from .universe import ExchangeInfoCache
from .weight import RequestWeightGovernor


@dataclass(slots=True)
class Service:
    scheduler: Scheduler
    client: BinanceHttpClient
    _closed: bool = False
    telegram_senders: tuple[TelegramSender, ...] = ()
    rapid_ws: Any | None = None
    rapid_coordinator: RapidCoordinator | None = None
    trend_runtime: Any | None = None

    async def _close_once(self) -> None:
        if not self._closed:
            self._closed = True
            results = await asyncio.gather(
                self.client.aclose(),
                *(sender.aclose() for sender in self.telegram_senders),
                return_exceptions=True,
            )
            if any(isinstance(result, BaseException) for result in results):
                raise RuntimeError("one or more service resources failed to close") from None

    async def run(self) -> None:
        try:
            if self.rapid_coordinator is not None:
                await self.rapid_coordinator.start()
            if self.rapid_ws is not None:
                await self.rapid_ws.start()
            if self.trend_runtime is not None:
                await self.trend_runtime.start()
            await self.scheduler.serve()
        finally:
            await self._shutdown_rapid(10)
            await self._shutdown_trend(10)
            await self._close_once()

    async def shutdown(self, *, timeout_seconds: float) -> None:
        await self.scheduler.shutdown(timeout_seconds=timeout_seconds)
        await self._shutdown_rapid(timeout_seconds)
        await self._shutdown_trend(timeout_seconds)
        await self._close_once()

    async def _shutdown_rapid(self, timeout_seconds: float) -> None:
        if self.rapid_ws is not None:
            await self.rapid_ws.shutdown(timeout_seconds)
        if self.rapid_coordinator is not None:
            await self.rapid_coordinator.shutdown(timeout_seconds)

    async def _shutdown_trend(self, timeout_seconds: float) -> None:
        if self.trend_runtime is not None:
            await self.trend_runtime.shutdown(timeout_seconds)


def compose_service(
    settings: Settings,
    *,
    delivery: DeliveryPort | None = None,
    admin: AdminPort | None = None,
    log_path: Path | None = None,
    now_ms: Any = lambda: int(time.time() * 1000),
    trend_runtime_factory: Callable[[ResourceArbiter], Any] | None = None,
) -> Service:
    trend_requested = settings.trend_alert_enabled or settings.trend_shadow_enabled
    if settings.trend_alert_enabled:
        raise ConfigurationError(
            "production trend composition is unavailable until T2 serializes an approved scorer"
        )
    if trend_requested and trend_runtime_factory is None:
        raise ConfigurationError(
            "trend runtime requires an explicitly composed frozen T2 evaluator; current T2 is NO_GO"
        )
    if not trend_requested and trend_runtime_factory is not None:
        raise ConfigurationError("injected trend runtime requires an explicit trend mode")
    secrets = (
        settings.telegram_bot_token or "",
        settings.telegram_chat_id or "",
        settings.telegram_admin_chat_id or "",
    )
    logger = configure_logging(settings.log_level, secrets)
    if settings.file_log_enabled:
        if log_path is None:
            log_path = Path(settings.operational_log_path)
        add_rotating_file_handler(
            logger,
            path=log_path,
            max_file_mb=settings.log_max_file_mb,
            backup_count=settings.log_backup_count,
            retention_days=settings.log_retention_days,
            secrets=secrets,
        )
    governor = RequestWeightGovernor(
        limit=2400,
        headroom=settings.request_weight_headroom,
        monotonic=time.monotonic,
        epoch_seconds=time.time,
    )
    transport = HttpxTransport(
        base_url=settings.binance_fapi_base_url,
        timeout_seconds=float(settings.request_timeout_seconds),
        concurrency=settings.http_concurrency,
    )
    client = BinanceHttpClient(
        transport=transport,
        governor=governor,
        max_retries=settings.max_retries,
        circuit=IpBanCircuit(monotonic=time.monotonic),
        request_timeout_seconds=float(settings.request_timeout_seconds),
    )
    telegram_senders: list[TelegramSender] = []
    shared_delivery: DeliveryPort | None = None
    rapid_admin = None
    if settings.telegram_enabled and delivery is None:
        assert settings.telegram_bot_token is not None
        assert settings.telegram_chat_id is not None
        main_sender = TelegramSender(
            token=settings.telegram_bot_token,
            chat_id=settings.telegram_chat_id,
            transport=HttpxTelegramTransport(
                timeout_seconds=float(settings.request_timeout_seconds)
            ),
            request_timeout_seconds=float(settings.request_timeout_seconds),
            max_retries=settings.max_retries,
        )
        delivery = main_sender
        telegram_senders.append(main_sender)
        if settings.telegram_admin_chat_id and admin is None:
            admin_sender = TelegramSender(
                token=settings.telegram_bot_token,
                chat_id=settings.telegram_admin_chat_id,
                transport=HttpxTelegramTransport(
                    timeout_seconds=float(settings.request_timeout_seconds)
                ),
                request_timeout_seconds=float(settings.request_timeout_seconds),
                max_retries=settings.max_retries,
            )
            admin = AdminRecovery(
                sender=admin_sender,
                cooldown=AdminAlertCooldown(settings.admin_alert_cooldown_seconds, secrets=secrets),
                redaction=AlertRedactionContext(
                    settings.telegram_bot_token,
                    settings.telegram_chat_id,
                    settings.telegram_admin_chat_id,
                ),
            )
            rapid_admin = _RapidAdminAdapter(admin)
            telegram_senders.append(admin_sender)
    if admin is not None and rapid_admin is None:
        rapid_admin = _RapidAdminAdapter(admin)
    if delivery is not None:
        shared_delivery = SerializedSender(delivery)
        delivery = shared_delivery
    cache = ExchangeInfoCache(
        ttl_seconds=settings.exchange_info_ttl_seconds, monotonic=time.monotonic
    )
    rapid_universe: set[str] = set()

    def update_rapid_universe(symbols: frozenset[str]) -> None:
        rapid_universe.clear()
        rapid_universe.update(symbols)

    async def rapid_headroom() -> bool:
        return bool((await governor.snapshot()).remaining >= 15)

    resource_arbiter = ResourceArbiter(
        rapid_concurrency=settings.rapid_verification_concurrency,
        rapid_budget_allowed=rapid_headroom,
    )
    trend_runtime = (
        trend_runtime_factory(resource_arbiter) if trend_runtime_factory is not None else None
    )
    if trend_runtime is not None:
        try:
            trend_runtime.validate_composition(
                alert_enabled=settings.trend_alert_enabled,
                shadow_enabled=settings.trend_shadow_enabled,
                policy_hash=settings.trend_calibration_artifact_sha256,
                arbiter=resource_arbiter,
            )
        except (AttributeError, ValueError) as exc:
            raise ConfigurationError(f"invalid trend runtime composition: {exc}") from exc
    sources = ProductionPipelineSources(
        client=client,
        governor=governor,
        exchange_cache=cache,
        settings=settings,
        now_ms=now_ms,
        on_universe=update_rapid_universe,
    )
    pipeline = ConcretePipelineAdapter(
        sources=sources,
        policy=PipelinePolicy(
            settings.min_5m_quote_volume,
            settings.min_5m_trade_count,
            settings.min_opportunity_score,
            top_n=settings.top_n,
            minimum_kline_coverage=Decimal("0.90"),
        ),
    )
    arbitrated_pipeline = _ArbitratedPipeline(pipeline, resource_arbiter)
    orchestrator = BatchOrchestrator(
        pipeline=arbitrated_pipeline,
        delivery=delivery,
        admin=admin,
        state=ReportState(),
        display_timezone=settings.display_timezone,
        minimum_kline_coverage=0.90,
        dry_run=settings.dry_run or not settings.telegram_enabled,
        logger=logger,
    )
    scheduler = Scheduler(
        orchestrator=orchestrator,
        grace_seconds=settings.report_grace_seconds,
        batch_timeout_seconds=float(settings.batch_timeout_seconds),
        now_ms=now_ms,
    )
    rapid_ws = None
    rapid_coordinator = None
    if settings.rapid_move_enabled:
        from .rapid_event_parser import RapidFrameResult
        from .rapid_ws_client import RapidWsClient, RapidWsSubsystem, WebsocketsConnector

        queue = RapidPendingQueue(settings.rapid_pending_queue_capacity)
        engine = RapidDetectionEngine(
            RapidRingBuffers(
                item_cap=settings.rapid_ring_item_cap,
                now_ms=now_ms,
                future_tolerance_ms=settings.rapid_ws_future_tolerance_seconds * 1000,
            ),
            RapidConfirmationTracker(timeout_ms=settings.rapid_confirmation_timeout_seconds * 1000),
        )
        generation = [0]
        rapid_state = RapidStateStore()

        async def on_frame(frame: RapidFrameResult) -> None:
            for observation in frame.accepted:
                result = engine.process(observation)
                if result.window is not None and result.window.evaluation is not None:
                    evaluation = result.window.evaluation
                    apply_reset_observation(
                        rapid_state,
                        symbol=observation.symbol,
                        observed_abs_return=abs(evaluation.return_60s),
                        now_ms=now_ms(),
                    )
                if result.pending is not None:
                    queue.offer(result.pending)

        def reset_generation(value: int) -> None:
            generation[0] = value
            engine.reset_generation()
            queue.invalidate_all()

        ws_client = RapidWsClient(
            connector=WebsocketsConnector(),
            url=settings.rapid_move_ws_url,
            universe=lambda: frozenset(rapid_universe),
            on_frame=on_frame,
            on_generation_reset=reset_generation,
            now_ms=now_ms,
            stale_seconds=settings.rapid_ws_stale_seconds,
            reconnect_min_seconds=float(settings.rapid_ws_reconnect_min_seconds),
            reconnect_max_seconds=float(settings.rapid_ws_reconnect_max_seconds),
            reconnect_jitter=float(settings.rapid_ws_reconnect_jitter),
            rotation_seconds=settings.rapid_ws_rotation_seconds,
            rotation_jitter_seconds=settings.rapid_ws_rotation_jitter_seconds,
            future_tolerance_ms=settings.rapid_ws_future_tolerance_seconds * 1000,
            invalid_storm_threshold=settings.rapid_ws_invalid_storm_threshold,
            invalid_storm_window_seconds=settings.rapid_ws_invalid_storm_window_seconds,
        )
        rapid_ws = RapidWsSubsystem(True, ws_client)
        if shared_delivery is None:
            # Dry-run uses a sender that is unreachable by policy and owns no resource.
            shared_delivery = _DryRunDelivery()
        verifier = RapidRestVerifier(
            source=ProductionRapidVerificationSource(
                client,
                deadline_seconds=settings.rapid_verification_deadline_seconds,
            ),
            universe=lambda: frozenset(rapid_universe),
            now_ms=now_ms,
            deadline_seconds=settings.rapid_verification_deadline_seconds,
            minimum_top_book_notional=settings.rapid_min_top_book_notional,
            maximum_last_mark_deviation_percent=(settings.rapid_max_last_mark_deviation_percent),
            current_generation=lambda: generation[0],
        )
        rapid_coordinator = RapidCoordinator(
            enabled=True,
            dry_run=settings.dry_run or not settings.telegram_enabled,
            queue=queue,
            verifier=verifier,
            sender=shared_delivery,
            state=rapid_state,
            arbiter=resource_arbiter,
            rate_cap=RapidRateCap(limit=settings.rapid_telegram_max_alerts_per_minute),
            now_ms=now_ms,
            generation=lambda: generation[0],
            admin=rapid_admin,
            worker_count=settings.rapid_verification_concurrency,
            event_deadline_seconds=settings.rapid_verification_deadline_seconds,
        )
    return Service(
        scheduler,
        client,
        telegram_senders=tuple(telegram_senders),
        rapid_ws=rapid_ws,
        rapid_coordinator=rapid_coordinator,
        trend_runtime=trend_runtime,
    )


class _DryRunDelivery:
    async def send(self, parts: tuple[str, ...], *, deadline: Any) -> Any:
        raise RuntimeError("dry-run delivery must never be called")


class _RapidAdminAdapter:
    def __init__(self, admin: AdminPort) -> None:
        self._admin = admin

    async def notify(self, code: Any, detail: str) -> None:
        await self._admin.alert(code=str(code), detail=detail)

    async def recovered(self, previous: Any) -> None:
        await self._admin.alert(
            code="RAPID_RECOVERED",
            detail=f"rapid pipeline recovered after {previous}",
        )


class _ArbitratedPipeline:
    def __init__(self, pipeline: PipelinePort, arbiter: ResourceArbiter) -> None:
        self._pipeline, self._arbiter = pipeline, arbiter

    async def build(self, *, as_of_ms: int, deadline: Any) -> Any:
        async with self._arbiter.periodic_slot():
            return await self._pipeline.build(as_of_ms=as_of_ms, deadline=deadline)
