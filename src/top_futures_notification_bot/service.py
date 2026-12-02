"""Production composition and lifecycle for the scheduled public-market service."""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Any

from .admin import AdminRecovery
from .binance_http import BinanceHttpClient, HttpxTransport, IpBanCircuit
from .config import Settings
from .logging_utils import add_rotating_file_handler, configure_logging
from .orchestration import AdminPort, BatchOrchestrator, DeliveryPort
from .pipeline_adapter import ConcretePipelineAdapter, PipelinePolicy, ProductionPipelineSources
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
            await self.scheduler.serve()
        finally:
            await self._close_once()

    async def shutdown(self, *, timeout_seconds: float) -> None:
        await self.scheduler.shutdown(timeout_seconds=timeout_seconds)
        await self._close_once()


def compose_service(
    settings: Settings,
    *,
    delivery: DeliveryPort | None = None,
    admin: AdminPort | None = None,
    log_path: Path | None = None,
    now_ms: Any = lambda: int(time.time() * 1000),
) -> Service:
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
            telegram_senders.append(admin_sender)
    cache = ExchangeInfoCache(
        ttl_seconds=settings.exchange_info_ttl_seconds, monotonic=time.monotonic
    )
    sources = ProductionPipelineSources(
        client=client,
        governor=governor,
        exchange_cache=cache,
        settings=settings,
        now_ms=now_ms,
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
    orchestrator = BatchOrchestrator(
        pipeline=pipeline,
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
    return Service(scheduler, client, telegram_senders=tuple(telegram_senders))
