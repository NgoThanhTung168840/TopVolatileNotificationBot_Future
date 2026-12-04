# Kế hoạch triển khai Rapid Move Alert — R1 đến R4

> **LEGACY — ĐÃ HOÀN TẤT NHƯNG KHÔNG CÒN LÀ NGHIỆP VỤ HIỆN HÀNH.** Không bật production behavior cũ. Migration đề xuất nằm tại [15-short-term-trend-implementation-proposal.md](15-short-term-trend-implementation-proposal.md).

## 1. Nguyên tắc

- Đây là workstream sau baseline Đợt 1–8; không sửa hành vi Periodic Opportunity Report nếu không có change request riêng.
- Mỗi đợt có branch/worktree riêng, independent review, test/evidence và Go/No-Go.
- Không code trước R1 contract review; không production-enable trước R4 approval.
- `RAPID_MOVE_ENABLED=false` mặc định cho tới khi pilot được duyệt.
- Mọi P0/P1 failure chặn merge của đợt; flaky test là failure.

## 2. Tổng quan

| Đợt | Mục tiêu | Phụ thuộc | Đầu ra |
|---|---|---|---|
| R1 | Contract, config, WebSocket transport và lifecycle | Business/design approved | Safe WS foundation + fixtures |
| R2 | Ring buffer, rolling detector, confirmation, queue/state | R1 | Pure deterministic detection engine |
| R3 | REST verification, Telegram, resource isolation | R2 | End-to-end dry-run/canary-ready alerts |
| R4 | Fault/load/soak/live reconciliation/pilot | R3 | Production decision package |

## 3. R1 — API contract và WebSocket foundation

### Work packages

- R1.1: Config/domain/reason codes và endpoint allowlist.
- R1.2: WSS transport `wss://fstream.binance.com/market/ws/!miniTicker@arr`.
- R1.3: Frame parser `E/s/c`, Decimal/timestamp/universe validation.
- R1.4: Ping/pong, stale watchdog, reconnect/backoff, pre-24h rotation.
- R1.5: Bounded lifecycle, shutdown và isolated health/counters.
- R1.6: Dependency lock/security/license review và fixture loader.

### Test bắt buộc

| ID | Pri | Test | Expected |
|---|---|---|---|
| R1-CFG-01 | P0 | Defaults/boundaries/invalid URL | Fail-fast; production allowlist exact |
| R1-SEC-01 | P0 | API key/order/user-data/static scan | Không tồn tại |
| R1-WS-01 | P0 | Valid/malformed/extra-field frames | Parse/quarantine đúng |
| R1-WS-02 | P0 | `E/s/c` missing/type/NaN/price<=0 | Reject exact reason |
| R1-WS-03 | P0 | Ping/pong/stale/disconnect | Reconnect bounded |
| R1-WS-04 | P0 | 24h forced rotation | Rotate, no task leak |
| R1-WS-05 | P0 | Routed vs legacy/wrong origin/path | Chỉ routed market accepted |
| R1-LIFE-01 | P0 | Shutdown during connect/read/backoff | Close once, bounded |
| R1-ISO-01 | P0 | WS failure while periodic fake runs | Periodic unaffected |
| R1-DEP-01 | P0 | Lock/audit/license/SBOM | Fail-closed and pass |

### Evidence và Go

- Contract/fixture report, reconnect timeline, dependency audit và task-leak report.
- Go khi mọi R1 P0/P1 pass, endpoint scan sạch, health isolation được review.
- Regression: toàn bộ baseline Đợt 1–8 feasible suite.

## 4. R2 — Detection engine và state thuần

### Work packages

- R2.1: Per-symbol bounded ring buffer/event ordering.
- R2.2: Exact rolling 60s/optional 30s reference selection.
- R2.3: Symmetric EXTREME/CRITICAL detector bằng Decimal.
- R2.4: Three-update confirmation và immutable pending event.
- R2.5: Priority/coalescing queue capacity 100, concurrency contract 4.
- R2.6: Pure Rapid state projection: cooldown/reset/upgrade/opposite direction.

### Test bắt buộc

| ID | Pri | Test | Expected |
|---|---|---|---|
| R2-WIN-01 | P0 | Reference before/at/after cutoff | Chọn at/before, không after |
| R2-WIN-02 | P0 | Sparse/duplicate/out-of-order/future | No interpolation/corruption |
| R2-THR-01 | P0 | ±14.999/15/15.001 | none/EXTREME/EXTREME |
| R2-THR-02 | P0 | ±19.999/20/20.001 | EXTREME/CRITICAL/CRITICAL |
| R2-CFM-01 | P0 | Spike/3 updates/flip/timeout | Confirmation exact |
| R2-QUE-01 | P0 | 100/101, coalesce, eviction | Bounded, deterministic priority |
| R2-STA-01 | P0 | duplicate/cooldown/upgrade/reset | One EXTREME + one upgrade max |
| R2-STA-02 | P0 | opposite direction/restart | Independent; restart warm-up |
| R2-MEM-01 | P0 | Multi-hour synthetic stream | Bounded buffer/tasks/memory |
| R2-PROP-01 | P1 | Randomized sign symmetry/order | Invariants hold |

### Evidence và Go

- Golden RM-G01–G04/G07, memory chart, state transition trace.
- Go khi engine thuần deterministic, không I/O, mọi boundary full precision pass.
- Regression: R1 + baseline suite.

## 5. R3 — Verification, output và tích hợp

### Work packages

- R3.1: REST verifier reuse universe/book/premium parsers.
- R3.2: Spread/top-book/Last–Mark/freshness gates và alert deadline.
- R3.3: Shared resource arbiter, periodic priority và rapid worker pool.
- R3.4: Rapid renderer, Telegram cap 6/min, commit-on-success.
- R3.5: Coordinator lifecycle/health/admin alert/redaction.
- R3.6: Feature flag/dry-run and end-to-end fixture pipeline.

### Test bắt buộc

| ID | Pri | Test | Expected |
|---|---|---|---|
| R3-VER-01 | P0 | Spread 4.99/5/5.01 | pass/pass/fail |
| R3-VER-02 | P0 | Top-book 9999.99/10000/10000.01 | fail/pass/pass |
| R3-VER-03 | P0 | Last–Mark 1.999/2/2.001 | pass/pass/fail |
| R3-VER-04 | P0 | stale/missing/schema/timeout/429/418 | Fail-closed; no send |
| R3-ARB-01 | P0 | Periodic starts amid rapid storm | Periodic priority/headroom preserved |
| R3-TG-01 | P0 | Up/down EXTREME/CRITICAL snapshots | Required fields, neutral content |
| R3-TG-02 | P0 | 6/min then seventh | Seventh suppressed/queued per policy |
| R3-TG-03 | P0 | send 429/timeout/malformed | No commit; retry bounded |
| R3-STA-01 | P0 | EXTREME send then CRITICAL upgrade | Exactly two successful alerts max |
| R3-ISO-01 | P0 | Rapid crash/failure matrix | Periodic score/state/send unchanged |
| R3-SEC-01 | P0 | Token/chat/URL/frame/log scan | No secret/raw history |
| R3-E2E-01 | P0 | W01→detect→verify→render→send | Expected terminal outcome |

### Evidence và Go

- Golden RM-G05/RM-G06/RM-G08, redacted Telegram snapshots, request budget and isolation trace.
- Go khi dry-run end-to-end pass, no periodic regression, feature flag remains off by default.
- Regression: R1–R2 + full baseline suite.

## 6. R4 — Resilience, load, live reconciliation và pilot

### Work packages

- R4.1: Fault matrix disconnect/reconnect/stale/schema/429/418/Telegram.
- R4.2: Alert-storm/load test for full universe and bounded queue/workers.
- R4.3: Joint soak with periodic scheduler and Rapid subsystem.
- R4.4: Live WebSocket contract smoke and 30-window reconciliation.
- R4.5: Telegram test-chat canary, threshold/reconnect/rotation rehearsal.
- R4.6: Pilot, evidence review, config approval, production enablement/rollback.

### Test bắt buộc

| ID | Pri | Test | Expected |
|---|---|---|---|
| R4-FLT-01 | P0 | Disconnect during warm-up/pending/verify | No false/duplicate alert |
| R4-FLT-02 | P0 | Reconnect storm/invalid-frame storm | Bounded backoff/degraded health |
| R4-FLT-03 | P0 | REST/Telegram outage combinations | No commit, periodic unaffected |
| R4-LOAD-01 | P0 | Full-universe 1s frames + burst | Queue<=100, workers<=4, memory bounded |
| R4-LOAD-02 | P0 | >6 valid alerts/min | Cap/priority deterministic |
| R4-SOAK-01 | P0 | Joint accelerated soak | No leak/state drift/headroom breach |
| R4-SOAK-02 | P0 | Real 24h+ dry-run | Connection rotation and schedule stable |
| R4-LIVE-01 | P0 | 30 rolling reconciliation samples | Event/reference/return exact |
| R4-CAN-01 | P0 | Telegram test-chat canary | Content/cooldown/upgrade correct |
| R4-OPS-01 | P0 | Enable/disable/rollback/restart | Safe, warm-up, no backfill |

Không cần chờ thị trường thật biến động 15–20%: threshold behavior live được xác minh bằng replay/synthetic fixtures; live WebSocket dùng để reconcile contract/timing.

### Evidence và production gate

- Fault matrix, queue/memory/task/latency charts, request-weight/headroom, 24h soak, 30-window sheet, canary và rollback record.
- Production Go chỉ khi người dùng duyệt rõ evidence/config và baseline periodic production gate cũng đã đạt.
- No-Go nếu còn P0/P1, false/duplicate alert, resource starvation, contract discrepancy, secret exposure hoặc periodic regression.

## 7. Branch/worktree đề xuất

| Đợt | Branch | Worktree |
|---|---|---|
| R1 | `codex/rapid-r1-websocket-contract` | `.worktrees/rapid-r1` |
| R2 | `codex/rapid-r2-detection-engine` | `.worktrees/rapid-r2` |
| R3 | `codex/rapid-r3-verification-alerting` | `.worktrees/rapid-r3` |
| R4 | `codex/rapid-r4-resilience-pilot` | `.worktrees/rapid-r4` |

Mỗi branch bắt đầu từ `main` đã merge đợt trước; không phát triển R2–R4 song song trên contract chưa ổn định.

## 8. Definition of Done chung

- Work package đúng scope, docs/contracts/fixtures đồng bộ.
- P0/P1 của đợt và regression trước đó pass.
- Ruff/mypy/security/secret/dependency/license/build gates pass.
- Evidence redacted, không raw tick/history dài hạn.
- Independent review trả MERGE; merge `--no-ff` vào main.
- Không tự bật production Telegram/Rapid feature.
