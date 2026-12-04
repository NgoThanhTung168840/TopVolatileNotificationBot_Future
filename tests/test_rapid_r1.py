from __future__ import annotations

import asyncio
import inspect
import json
import unittest
from collections.abc import Awaitable, Callable
from decimal import Decimal
from pathlib import Path

from top_futures_notification_bot.config import ConfigurationError, Settings
from top_futures_notification_bot.domain import ReasonCode
from top_futures_notification_bot.endpoints import (
    BINANCE_RAPID_WS_URL,
    is_allowed_rapid_ws_url,
)
from top_futures_notification_bot.rapid_event_parser import (
    MAX_FRAME_BYTES,
    RapidFrameError,
    RapidFrameResult,
    parse_rapid_frame,
)
from top_futures_notification_bot.rapid_ws_client import (
    RapidConnection,
    RapidWsClient,
    RapidWsHealth,
    RapidWsSubsystem,
)

NOW = 1_796_342_400_000
ROOT = Path(__file__).resolve().parents[1]


class RapidR1ConfigSecurityTests(unittest.TestCase):
    def test_r1_cfg_01_defaults_boundaries_and_invalid_values(self) -> None:
        defaults = Settings.from_env({})
        self.assertFalse(defaults.rapid_move_enabled)
        self.assertEqual(defaults.rapid_move_ws_url, BINANCE_RAPID_WS_URL)
        enabled = Settings.from_env({"RAPID_MOVE_ENABLED": "true"})
        self.assertTrue(enabled.rapid_move_enabled)
        invalid = (
            {"RAPID_MOVE_WS_URL": "wss://fstream.binance.com/ws/!miniTicker@arr"},
            {"RAPID_WS_RECONNECT_MIN_SECONDS": "0"},
            {"RAPID_WS_RECONNECT_MIN_SECONDS": "2", "RAPID_WS_RECONNECT_MAX_SECONDS": "1"},
            {"RAPID_WS_RECONNECT_JITTER": "1.01"},
            {"RAPID_WS_ROTATION_SECONDS": "86400"},
        )
        for env in invalid:
            with self.subTest(env=env), self.assertRaises(ConfigurationError):
                Settings.from_env(env)

    def test_r1_ws_05_exact_url_matrix(self) -> None:
        self.assertTrue(is_allowed_rapid_ws_url(BINANCE_RAPID_WS_URL))
        rejected = (
            "ws://fstream.binance.com/market/ws/!miniTicker@arr",
            "wss://fstream.binance.com/ws/!miniTicker@arr",
            "wss://stream.binance.com/market/ws/!miniTicker@arr",
            "wss://fstream.binance.com:444/market/ws/!miniTicker@arr",
            "wss://user@fstream.binance.com/market/ws/!miniTicker@arr",
            "wss://fstream.binance.com/market/ws/!miniTicker@arr?x=1",
            "wss://fstream.binance.com/market/ws/btcusdt@miniTicker",
        )
        for url in rejected:
            with self.subTest(url=url):
                self.assertFalse(is_allowed_rapid_ws_url(url))

    def test_r1_dep_01_websocket_transport_has_hardened_arguments(self) -> None:
        source = inspect.getsource(
            __import__("top_futures_notification_bot.rapid_ws_client", fromlist=["x"])
        )
        for contract in (
            "proxy=None",
            "max_size=",
            "max_queue=",
            "open_timeout=",
            "close_timeout=",
            "compression=None",
        ):
            self.assertIn(contract, source)
        runtime_lock = (ROOT / "requirements-runtime.lock").read_text(encoding="utf-8")
        self.assertIn("websockets==15.0.1", runtime_lock)
        self.assertIn("--hash=sha256:", runtime_lock)


class RapidR1ParserTests(unittest.TestCase):
    def parse(self, payload: object) -> RapidFrameResult:
        return parse_rapid_frame(
            json.dumps(payload),
            universe=frozenset({"BTCUSDT"}),
            received_monotonic=1,
            now_ms=NOW,
            future_tolerance_ms=5_000,
        )

    def test_r1_ws_01_valid_malformed_extra_and_fixture_metadata(self) -> None:
        frame = (ROOT / "tests/fixtures/rapid_move/websocket/frames/valid.json").read_text()
        result = parse_rapid_frame(
            frame,
            universe=frozenset({"BTCUSDT"}),
            received_monotonic=1,
            now_ms=NOW,
            future_tolerance_ms=5_000,
        )
        self.assertEqual(result.accepted[0].price, Decimal("90000.50"))
        mixed = self.parse([{"e": "24hrMiniTicker", "E": NOW, "s": "BTCUSDT", "c": "1"}, 1])
        self.assertEqual(len(mixed.accepted), 1)
        self.assertEqual(mixed.rejected[0].reason, ReasonCode.RAPID_INVALID_RECORD)
        manifest = json.loads((ROOT / "tests/fixtures/rapid_move/manifests/r1.json").read_text())
        self.assertTrue(manifest["synthetic"])
        self.assertIn("verified_utc", manifest)

    def test_r1_ws_02_required_fields_types_price_and_future(self) -> None:
        variants = (
            (
                {"e": "24hrMiniTicker", "E": True, "s": "BTCUSDT", "c": "1"},
                ReasonCode.RAPID_INVALID_EVENT_TIME,
            ),
            ({"e": "bad", "E": NOW, "s": "BTCUSDT", "c": "1"}, ReasonCode.RAPID_INVALID_RECORD),
            (
                {"e": "24hrMiniTicker", "E": NOW, "s": "BTCUSDT", "c": "NaN"},
                ReasonCode.RAPID_INVALID_PRICE,
            ),
            (
                {"e": "24hrMiniTicker", "E": NOW, "s": "BTCUSDT", "c": "1e2"},
                ReasonCode.RAPID_INVALID_PRICE,
            ),
            (
                {"e": "24hrMiniTicker", "E": NOW, "s": "BTCUSDT", "c": 1},
                ReasonCode.RAPID_INVALID_PRICE,
            ),
            (
                {"e": "24hrMiniTicker", "E": NOW, "s": "BTCUSDT", "c": "0"},
                ReasonCode.RAPID_INVALID_PRICE,
            ),
            (
                {"e": "24hrMiniTicker", "E": NOW + 5_001, "s": "BTCUSDT", "c": "1"},
                ReasonCode.RAPID_FUTURE_EVENT,
            ),
        )
        for record, reason in variants:
            with self.subTest(record=record):
                self.assertEqual(self.parse([record]).rejected[0].reason, reason)

    def test_r1_ws_01_duplicate_relevant_records_are_preserved_for_r2(self) -> None:
        record = {"e": "24hrMiniTicker", "E": NOW, "s": "BTCUSDT", "c": "1"}
        result = self.parse([record, {**record, "c": "2"}])
        self.assertEqual(len(result.accepted), 2)
        self.assertEqual(result.accepted[0].price, Decimal("1"))
        self.assertEqual(result.accepted[1].price, Decimal("2"))
        self.assertFalse(result.rejected)

    def test_r1_ws_01_mixed_all_market_unknown_is_separate_from_malformed(self) -> None:
        valid = {"e": "24hrMiniTicker", "E": NOW, "s": "BTCUSDT", "c": "1"}
        unknown = {**valid, "s": "ETHUSDT"}
        result = self.parse([unknown, valid, 1])
        self.assertEqual([item.symbol for item in result.accepted], ["BTCUSDT"])
        self.assertEqual(
            [item.reason for item in result.rejected],
            [ReasonCode.RAPID_UNKNOWN_SYMBOL, ReasonCode.RAPID_INVALID_RECORD],
        )

    def test_r1_ws_01_rejections_are_per_record_and_never_overwritten(self) -> None:
        bad = {"e": "bad", "E": NOW, "s": "BTCUSDT", "c": "1"}
        result = self.parse([bad, bad, 1])
        self.assertEqual([item.index for item in result.rejected], [0, 1, 2])
        self.assertEqual(len(result.rejected), 3)

    def test_r1_ws_01_invalid_root_utf8_and_oversized(self) -> None:
        for frame in ("{}", "bad", b"\xff", b"[" + b" " * MAX_FRAME_BYTES):
            with self.subTest(size=len(frame)), self.assertRaises(RapidFrameError):
                parse_rapid_frame(
                    frame,
                    universe=frozenset(),
                    received_monotonic=1,
                    now_ms=NOW,
                    future_tolerance_ms=0,
                )


class FakeConnection(RapidConnection):
    def __init__(self) -> None:
        self.frames: asyncio.Queue[str | bytes | BaseException] = asyncio.Queue()
        self.close_calls = 0
        self.ping_calls = 0
        self.never_close = False
        self.ping_fails = False

    async def recv(self) -> str | bytes:
        item = await self.frames.get()
        if isinstance(item, BaseException):
            raise item
        return item

    async def ping(self) -> Awaitable[float]:
        self.ping_calls += 1
        if self.ping_fails:
            raise TimeoutError("pong missing")
        future: asyncio.Future[float] = asyncio.get_running_loop().create_future()
        future.set_result(0.001)
        return future

    async def close(self) -> None:
        self.close_calls += 1
        if self.never_close:
            await asyncio.Event().wait()


class FakeConnector:
    def __init__(
        self, connection: FakeConnection, *, fail: bool = False, never: bool = False
    ) -> None:
        self.connection, self.fail, self.never = connection, fail, never
        self.calls = 0

    async def connect(self, _url: str) -> RapidConnection:
        self.calls += 1
        if self.never:
            await asyncio.Event().wait()
        if self.fail:
            raise OSError("dns/tls/proxy/redirect failure")
        return self.connection


class HealthyThenDisconnectConnection(FakeConnection):
    def __init__(self, clock: list[float]) -> None:
        super().__init__()
        self.clock = clock

    async def recv(self) -> str | bytes:
        self.clock[0] += 61
        raise OSError("remote close after healthy lifetime")


class FailureHealthyConnector:
    def __init__(self, healthy: RapidConnection) -> None:
        self.calls = 0
        self.healthy = healthy

    async def connect(self, _url: str) -> RapidConnection:
        self.calls += 1
        if self.calls in {1, 2} or self.calls >= 4:
            raise OSError("connect failed")
        return self.healthy


class RapidR1LifecycleTests(unittest.TestCase):
    def client(
        self,
        connector: FakeConnector,
        *,
        stale: float = 0.01,
        rotation: float = 3600,
        storm_threshold: int = 20,
        on_backoff: Callable[[float], None] = lambda _delay: None,
    ) -> RapidWsClient:
        async def consume(_result: RapidFrameResult) -> None:
            return None

        return RapidWsClient(
            connector=connector,
            url=BINANCE_RAPID_WS_URL,
            universe=lambda: frozenset({"BTCUSDT"}),
            on_frame=consume,
            on_generation_reset=lambda _generation: None,
            stale_seconds=stale,
            reconnect_min_seconds=0.01,
            reconnect_max_seconds=0.02,
            reconnect_jitter=0,
            rotation_seconds=rotation,
            rotation_jitter_seconds=0,
            now_ms=lambda: NOW,
            invalid_storm_threshold=storm_threshold,
            invalid_storm_window_seconds=1,
            close_timeout_seconds=0.02,
            on_backoff=on_backoff,
        )

    def test_r1_ws_03_pong_health_avoids_stale_reconnect(self) -> None:
        asyncio.run(self._pong_health())

    async def _pong_health(self) -> None:
        connection = FakeConnection()
        connector = FakeConnector(connection)
        client = self.client(connector)
        await client.start()
        await asyncio.sleep(0.035)
        self.assertGreaterEqual(client.counters.pongs, 2)
        self.assertEqual(connector.calls, 1)
        await client.shutdown()
        self.assertEqual(connection.close_calls, 1)

    def test_r1_ws_04_rotation_and_generation_reset_once(self) -> None:
        asyncio.run(self._rotation())

    async def _rotation(self) -> None:
        connection = FakeConnection()
        connector = FakeConnector(connection)
        generations: list[int] = []
        client = self.client(connector, stale=1, rotation=0.02)
        client._on_generation_reset = generations.append
        await client.start()
        await asyncio.sleep(0.055)
        await client.shutdown()
        self.assertGreaterEqual(client.counters.rotations, 1)
        self.assertEqual(generations, list(range(1, len(generations) + 1)))

    def test_r1_life_01_shutdown_during_backoff_is_bounded(self) -> None:
        asyncio.run(self._shutdown_backoff())

    async def _shutdown_backoff(self) -> None:
        connector = FakeConnector(FakeConnection(), fail=True)
        client = self.client(connector)
        await client.start()
        await asyncio.sleep(0)
        await asyncio.wait_for(client.shutdown(), timeout=0.1)
        self.assertFalse(client.health_snapshot().running)

    def test_r1_iso_01_disabled_has_zero_network_or_task(self) -> None:
        asyncio.run(self._disabled())

    async def _disabled(self) -> None:
        connector = FakeConnector(FakeConnection())
        client = self.client(connector)
        subsystem = RapidWsSubsystem(False, client)
        await subsystem.start()
        self.assertEqual(connector.calls, 0)
        self.assertIsNone(client._task)
        await subsystem.shutdown()

    def test_r1_iso_01_failure_does_not_affect_periodic_task(self) -> None:
        asyncio.run(self._isolation())

    async def _isolation(self) -> None:
        connector = FakeConnector(FakeConnection(), fail=True)
        client = self.client(connector)
        periodic_runs = 0

        async def periodic() -> None:
            nonlocal periodic_runs
            for _ in range(3):
                periodic_runs += 1
                await asyncio.sleep(0.005)

        await client.start()
        await periodic()
        await client.shutdown()
        self.assertEqual(periodic_runs, 3)

    def test_r1_life_01_connect_recv_close_never_return_is_bounded(self) -> None:
        asyncio.run(self._never_return_cases())

    async def _never_return_cases(self) -> None:
        connect_client = self.client(FakeConnector(FakeConnection(), never=True))
        await connect_client.start()
        await asyncio.sleep(0)
        await asyncio.wait_for(connect_client.shutdown(0.05), timeout=0.1)
        self.assertFalse(connect_client.health_snapshot().running)
        self.assertFalse(any(task.get_name() == "rapid-ws-client" for task in asyncio.all_tasks()))

        connection = FakeConnection()
        connection.never_close = True
        recv_client = self.client(FakeConnector(connection), stale=10)
        await recv_client.start()
        await asyncio.sleep(0)
        await asyncio.wait_for(recv_client.shutdown(0.05), timeout=0.1)
        self.assertEqual(connection.close_calls, 1)
        self.assertIsNone(recv_client._task)
        self.assertFalse(any(task.get_name() == "rapid-ws-client" for task in asyncio.all_tasks()))

    def test_r1_ws_storm_boundary_reconnects_and_counts_every_record(self) -> None:
        asyncio.run(self._storm_boundary())

    async def _storm_boundary(self) -> None:
        connection = FakeConnection()
        bad = json.dumps([1, 2])
        await connection.frames.put(bad)
        await connection.frames.put(bad)
        delays: list[float] = []
        client = self.client(
            FakeConnector(connection), stale=10, storm_threshold=4, on_backoff=delays.append
        )
        await client.start()
        for _ in range(20):
            if client.counters.invalid_storms:
                break
            await asyncio.sleep(0.001)
        reason = client.health_snapshot().reason
        await client.shutdown(0.1)
        self.assertEqual(client.counters.invalid_records, 4)
        self.assertEqual(client.counters.invalid_storms, 1)
        self.assertEqual(reason, ReasonCode.RAPID_INVALID_STORM)
        self.assertEqual(delays[0], 0.01)

    def test_r1_ws_unknown_symbols_do_not_contribute_to_invalid_storm(self) -> None:
        asyncio.run(self._unknown_not_storm())

    async def _unknown_not_storm(self) -> None:
        connection = FakeConnection()
        unknown = {"e": "24hrMiniTicker", "E": NOW, "s": "ETHUSDT", "c": "1"}
        await connection.frames.put(json.dumps([unknown, unknown, unknown, unknown]))
        client = self.client(FakeConnector(connection), stale=10, storm_threshold=4)
        await client.start()
        for _ in range(10):
            if client.counters.invalid_records >= 4:
                break
            await asyncio.sleep(0.001)
        self.assertEqual(client.counters.invalid_records, 4)
        self.assertEqual(client.counters.invalid_storms, 0)
        await client.shutdown(0.1)

    def test_r1_ws_failure_backoff_is_exponential_bounded_with_jitter(self) -> None:
        asyncio.run(self._backoff_policy())

    async def _backoff_policy(self) -> None:
        delays: list[float] = []
        client = self.client(FakeConnector(FakeConnection(), fail=True), on_backoff=delays.append)
        await client.start()
        for _ in range(100):
            if len(delays) >= 4:
                break
            await asyncio.sleep(0.001)
        await client.shutdown(0.1)
        self.assertEqual(delays[:4], [0.01, 0.02, 0.02, 0.02])

    def test_r1_ws_long_healthy_remote_disconnect_resets_backoff_to_minimum(self) -> None:
        asyncio.run(self._healthy_reset())

    async def _healthy_reset(self) -> None:
        clock = [0.0]
        delays: list[float] = []
        connection = HealthyThenDisconnectConnection(clock)

        async def consume(_result: RapidFrameResult) -> None:
            return None

        client = RapidWsClient(
            connector=FailureHealthyConnector(connection),
            url=BINANCE_RAPID_WS_URL,
            universe=lambda: frozenset({"BTCUSDT"}),
            on_frame=consume,
            on_generation_reset=lambda _generation: None,
            monotonic=lambda: clock[0],
            reconnect_min_seconds=0.001,
            reconnect_max_seconds=0.01,
            reconnect_jitter=0,
            rotation_seconds=1000,
            rotation_jitter_seconds=0,
            healthy_reset_seconds=60,
            on_backoff=delays.append,
        )
        await client.start()
        for _ in range(100):
            if len(delays) >= 3:
                break
            await asyncio.sleep(0.001)
        await client.shutdown(0.1)
        self.assertEqual(delays[:3], [0.001, 0.002, 0.001])

    def test_r1_health_snapshot_during_backoff_for_all_session_outcomes(self) -> None:
        asyncio.run(self._health_outcomes())

    async def _health_outcomes(self) -> None:
        async def capture_case(
            connection: FakeConnection, *, stale: float = 10, rotation: float = 3600
        ) -> RapidWsHealth:
            snapshots: list[RapidWsHealth] = []
            client: RapidWsClient

            def capture(_delay: float) -> None:
                snapshots.append(client.health_snapshot())

            client = self.client(
                FakeConnector(connection),
                stale=stale,
                rotation=rotation,
                on_backoff=capture,
            )
            await client.start()
            for _ in range(100):
                if snapshots:
                    break
                await asyncio.sleep(0.001)
            await client.shutdown(0.1)
            return snapshots[0]

        stale_connection = FakeConnection()
        stale_connection.ping_fails = True
        stale = await capture_case(stale_connection, stale=0.001)
        self.assertFalse(stale.ready)
        self.assertTrue(stale.degraded)
        self.assertEqual(stale.reason, ReasonCode.RAPID_WS_STALE)
        self.assertEqual(stale.counters.stale_disconnects, 1)

        remote_connection = FakeConnection()
        await remote_connection.frames.put(OSError("remote close"))
        remote = await capture_case(remote_connection)
        self.assertFalse(remote.ready)
        self.assertTrue(remote.degraded)
        self.assertEqual(remote.reason, ReasonCode.RAPID_WS_REMOTE_ERROR)
        self.assertEqual(remote.counters.remote_disconnects, 1)

        rotation = await capture_case(FakeConnection(), stale=1, rotation=0.001)
        self.assertFalse(rotation.ready)
        self.assertFalse(rotation.degraded)
        self.assertIsNone(rotation.reason)
        self.assertEqual(rotation.counters.rotations, 1)
