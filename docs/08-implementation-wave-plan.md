# Kế hoạch thực thi theo đợt và cổng kiểm thử

## 1. Mục tiêu và quy tắc điều phối

Tài liệu này chuyển Delivery Plan thành backlog triển khai có thể giao việc và nghiệm thu. Chưa đợt nào được bắt đầu trước khi người dùng duyệt Đợt 0.

Quy tắc bắt buộc:

- Thực hiện tuần tự theo dependency; không merge đợt sau khi gate đợt trước chưa đạt.
- Mỗi thay đổi phải có test cùng đợt, không dồn test về cuối.
- `P0` test là blocking; `P1` test phải đạt trước khi đóng đợt; `P2` có thể lên backlog chỉ khi không ảnh hưởng correctness/safety.
- Regression suite là tích lũy: Đợt N phải chạy lại toàn bộ test P0/P1 của Đợt 1…N−1.
- Live test không thay thế fixture/golden test; production Telegram chỉ mở ở đợt cuối.
- Evidence được lưu như CI/test report ngắn gọn, không lưu raw market/report history dài hạn.

## 2. Bản đồ các đợt

| Đợt | Tên | Phụ thuộc | Kích thước tương đối | Đầu ra chính |
|---:|---|---|---|---|
| 0 | Phê duyệt và khóa baseline | Không | S | Approved docs/config/API contract |
| 1 | Foundation và quality gates | 0 | M | Project skeleton, CI, config, domain primitives |
| 2 | Binance core REST và time/universe | 1 | M | HTTP client, time, exchangeInfo, ticker 24h |
| 3 | Kline pipeline và candle metrics | 2 | L | 65-candle collector, validators, metrics/gates |
| 4 | Book snapshot, percentile và Top 20 | 3 | L | Spread gate, universe ranks, Top 15+5, breadth |
| 5 | Premium/OI enrichment và Top 3 | 4 | L | Enriched score, final ranking, rejection reasons |
| 6 | Telegram, state và output | 5 | L | Renderer, sender, streak, atomic state commit |
| 7 | Scheduler, resilience và observability | 6 | L | End-to-end batch, no-overlap, failure policies |
| 8 | Dry-run, pilot và production gate | 7 | L/elapsed | Soak/pilot evidence, canary, release |

Critical path: `0 → 1 → 2 → 3 → 4 → 5 → 6 → 7 → 8`.

## 3. Đợt 0 — Phê duyệt và khóa baseline — HOÀN TẤT

> Đã được chủ dự án duyệt toàn bộ ngày 2026-12-03 (Asia/Bangkok). Baseline được gắn nhãn `design-v1`; cổng bắt đầu Đợt 1 đã mở.

### Phạm vi triển khai

- Duyệt `01`–`08`, toàn bộ checkbox ảnh hưởng correctness/safety.
- Chốt Python/runtime, dependency policy, một active instance và no-backfill.
- Xác minh lại Binance endpoint/field/weight và Telegram message contract.
- Gắn version cho baseline tài liệu, ví dụ `design-v1`.

### Ngoài phạm vi

- Không source code, dependency installation, token thật hoặc live API capture.

### Test bắt buộc

| ID | Pri | Test | Expected |
|---|---|---|---|
| D0-T01 | P0 | Cross-reference công thức/default giữa `01`, `03`, `04`, `05` | Không mâu thuẫn |
| D0-T02 | P0 | Forbidden scan: Swing/Open, spread 30 bps, order endpoint, API key | Không match sai |
| D0-T03 | P0 | Official-doc review endpoint/field/weight | Có ngày và URL xác minh |
| D0-T04 | P1 | Markdown link/heading/table check | Không broken internal link |
| D0-T05 | P0 | Approval audit | Không checkbox tự động được tick |

### Bằng chứng và cổng thoát

- Evidence: checklist được người dùng xác nhận và API catalog có ngày xác minh.
- Go khi: không còn open decision ảnh hưởng contract/batch/output.
- No-Go khi: runtime, OI policy, state semantics hoặc threshold chưa được duyệt.

## 4. Đợt 1 — Foundation và quality gates

### Work packages

- W1.1: Project/package layout độc lập và entrypoint chưa chạy scheduler thật.
- W1.2: Typed environment configuration và fail-fast validation.
- W1.3: Domain primitives: timestamp, Decimal parsing, reason codes, result types.
- W1.4: Test runner, lint, type check, coverage, secret/dependency scan, CI.
- W1.5: Endpoint/base-domain allowlist và structured-log redaction.

### Test bắt buộc

| ID | Pri | Test | Expected |
|---|---|---|---|
| D1-CFG-01 | P0 | Load toàn bộ default đã duyệt | Giá trị/type chính xác |
| D1-CFG-02 | P0 | Threshold âm, TOP_N>20, timezone sai, timeout sai | Startup fail rõ ràng |
| D1-CFG-03 | P0 | Telegram enabled nhưng thiếu token/chat | Startup fail; không log secret |
| D1-DOM-01 | P0 | Decimal/timestamp parser với valid/NaN/Infinity/null | Invalid bị reject, không thành 0 |
| D1-SEC-01 | P0 | Scan repository/log fixtures cho secret | Không secret |
| D1-SEC-02 | P0 | Static scan endpoint | Không account/order/API-key path |
| D1-ISO-01 | P0 | Dependency/import/Git audit | Không tham chiếu bot Spot |
| D1-CI-01 | P1 | Lint + type + unit + security pipeline | Tất cả pass |

### Bằng chứng và cổng thoát

- Evidence: CI report, dependency manifest, redaction test report.
- Go khi: skeleton start/stop clean; config/domain tests pass 100%; không production network call.
- Regression: toàn bộ D0.

## 5. Đợt 2 — Binance core REST, time và universe

### Work packages

- W2.1: Async HTTP adapter với pool, timeout, retry, jitter và cancellation.
- W2.2: Server time/clock-skew và `BatchWindow` half-open.
- W2.3: exchangeInfo TTL cache và universe filter.
- W2.4: all-symbol ticker 24h và gate `MIN_24H_QUOTE_VOLUME`.
- W2.5: Request-weight governor, 429/418 handling và operational metadata.

### Test bắt buộc

| ID | Pri | Test | Expected |
|---|---|---|---|
| D2-HTTP-01 | P0 | 200 valid/malformed JSON/missing field | Normalize hoặc contract error đúng |
| D2-HTTP-02 | P0 | Timeout, reset, 5xx | Tối đa 2 retry, backoff+jitter |
| D2-HTTP-03 | P0 | 429 + Retry-After | Dừng phát request mới, tôn trọng delay |
| D2-HTTP-04 | P0 | 418 | Cancel batch, không retry dồn dập |
| D2-TIME-01 | P0 | 04:59.999/05:00.000, qua giờ/ngày | `as_of` và interval chính xác |
| D2-TIME-02 | P0 | Clock skew vượt tolerance | Fail technical batch |
| D2-UNI-01 | P0 | USDT/USDC, perpetual/delivery, trading/non-trading | Chỉ đúng universe |
| D2-UNI-02 | P1 | Cache hit/expire/refresh failure | TTL/failure policy đúng |
| D2-LIQ-01 | P0 | 24h quote volume dưới/bằng/trên 20M | Gate boundary đúng |
| D2-WGT-01 | P0 | Budget normal/retry và 25% headroom | Không vượt projected budget |

### Bằng chứng và cổng thoát

- Evidence: contract report B01–B03, retry timeline, weight ledger.
- Go khi: core resources tạo được immutable snapshot; không endpoint ngoài allowlist.
- Regression: D0–D1.

## 6. Đợt 3 — Kline pipeline và candle metrics

### Work packages

- W3.1: Kline fan-out `limit=65`, `endTime=as_of-1ms`, concurrency 8/batch 25.
- W3.2: Tuple parser và 65-candle continuity validator.
- W3.3: Swing, Return, Position 5m, Volume, RVOL, Trade Count, Activity.
- W3.4: Candle/5m liquidity gates và kline success ratio policy.
- W3.5: Golden fixtures G01/G02 và property tests.

### Test bắt buộc

| ID | Pri | Test | Expected |
|---|---|---|---|
| D3-KLN-01 | P0 | Đúng 65 candle liên tục | Accept |
| D3-KLN-02 | P0 | 64/66, gap, duplicate, future/open candle | Reject đúng reason |
| D3-KLN-03 | P0 | Current 5 candle xuất hiện trong baseline | Test phải phát hiện sai lệch |
| D3-KLN-04 | P0 | OHLC invalid, Low=0, negative volume/trades | Reject; không default 0 |
| D3-MET-01 | P0 | Open khác Low rõ rệt | Swing chia `min Low`, không Open |
| D3-MET-02 | P0 | High=Low và close tại low/high | Position invalid hoặc 0/100 đúng |
| D3-MET-03 | P0 | 12 baseline windows + current | RVOL/Activity median đúng |
| D3-GATE-01 | P0 | Volume 5m 99,999/100,000/100,001 | Boundary đúng |
| D3-GATE-02 | P0 | Trades 199/200/201 | Boundary đúng |
| D3-COV-01 | P0 | Kline success 89.9%/90% | Fail/pass batch đúng policy |
| D3-LOAD-01 | P1 | >500 symbol fixture | Concurrency, memory và budget hợp lệ |

### Bằng chứng và cổng thoát

- Evidence: bảng tính tay so expected/actual; property report; rejection-count trace.
- Go khi: mọi candle metric tái lập; không symbol thiếu 65 candle đi tiếp.
- Regression: D0–D2.

## 7. Đợt 4 — Book snapshot, universe percentile và Top 20

### Work packages

- W4.1: all-symbol bookTicker mapping/freshness.
- W4.2: Spread/top-book notional và hard gate 5 bps.
- W4.3: Average-rank percentile toàn universe.
- W4.4: Preliminary Score, Swing Rank, Top 15 + Top 5 selector.
- W4.5: Market breadth và BTC/ETH candle context.

### Test bắt buộc

| ID | Pri | Test | Expected |
|---|---|---|---|
| D4-BOOK-01 | P0 | Zero/crossed/stale/missing book | Reject đúng reason |
| D4-BOOK-02 | P0 | Spread 4.99/5.00/5.01 bps | Pass/pass/reject |
| D4-BOOK-03 | P0 | Bid/ask price×qty | Top-book là min hai phía |
| D4-PCT-01 | P0 | N=1, N=2, all ties, mixed ties | Công thức percentile đúng |
| D4-PCT-02 | P0 | Shuffle input | Percentile/order không đổi |
| D4-PCT-03 | P1 | Quiet universe + extreme outlier | Score nằm `[0,100]` |
| D4-SEL-01 | P0 | Swing outlier ngoài composite Top 15 | Vẫn vào supplemental Top 5 |
| D4-SEL-02 | P0 | Overlap/ties/ít hơn 20 symbol | Dedupe, ≤20, deterministic |
| D4-CTX-01 | P1 | Up/down/flat, median, RVOL >2 | Breadth đúng |
| D4-CTX-02 | P1 | BTC hoặc ETH lỗi | N/A; batch vẫn tiếp tục |

### Bằng chứng và cổng thoát

- Evidence: universe rank table cho fixture; selection trace chỉ rõ 15 composite/5 Swing.
- Go khi: percentile candle không bị tính lại trong Top 20; output enrich ≤20.
- Regression: D0–D3.

## 8. Đợt 5 — Premium/OI enrichment và Opportunity Top 3

### Work packages

- W5.1: all-symbol premiumIndex mapping/freshness.
- W5.2: OI two-period collector/alignment bằng `sumOpenInterestValue`.
- W5.3: Funding, Basis, OI Change và enriched percentiles.
- W5.4: Năm component, Opportunity Score và final gates/ranking.
- W5.5: Score breakdown/rejection reason observability.

### Test bắt buộc

| ID | Pri | Test | Expected |
|---|---|---|---|
| D5-PRM-01 | P0 | Missing/stale/mark-index≤0 | Candidate bị loại |
| D5-OI-01 | P0 | Hai period đúng và response đảo thứ tự | Align/tính đúng |
| D5-OI-02 | P0 | Missing prior/current, duplicate, stale, prior=0 | Reject đúng reason |
| D5-OI-03 | P0 | OI âm/dương cùng magnitude | Activity bằng nhau; display giữ dấu |
| D5-SCR-01 | P0 | Golden component | Volatility 20/50/30 đúng |
| D5-SCR-02 | P0 | Golden final | Trọng số 40/20/15/15/10 đúng |
| D5-SCR-03 | P0 | Score 59.99/60/60.01 | Gate boundary đúng, không round sớm |
| D5-RNK-01 | P0 | 0/1/2/3/>3 qualified | Output 0–3 đúng |
| D5-RNK-02 | P0 | Final ties | Tie-break deterministic |
| D5-MSG-01 | P1 | Score description | Không mô tả như xác suất thắng |

### Bằng chứng và cổng thoát

- Evidence: raw→percentile→component→final score trace; rejection report.
- Go khi: mọi Top 3 candidate đủ field/gate; không missing data thành 0.
- Regression: D0–D4.

## 9. Đợt 6 — Telegram, state và presentation

### Work packages

- W6.1: Neutral HTML renderer và multi-part splitter.
- W6.2: Telegram sender, retry_after và partial-delivery result.
- W6.3: In-memory NEW/UP/DOWN/HOLD/streak projection.
- W6.4: Atomic commit-on-success, heartbeat và admin alert cooldown.
- W6.5: Snapshot/content/security tests.

### Test bắt buộc

| ID | Pri | Test | Expected |
|---|---|---|---|
| D6-STATE-01 | P0 | `#3 NEW×1→#2 UP×2→#1 UP×3→#1 HOLD×4` | State/streak đúng |
| D6-STATE-02 | P0 | Rời/quay lại/restart | `NEW×1` đúng |
| D6-STATE-03 | P0 | Send fail/partial multi-part | Không commit state |
| D6-TG-01 | P0 | 0/1/2/3 candidate snapshots | Format/fields đúng |
| D6-TG-02 | P0 | HTML special chars/Unicode | Escape đúng |
| D6-TG-03 | P0 | >4096 chars | Split tại boundary, part order đúng |
| D6-TG-04 | P0 | Swing Rank/Futures link | Đúng symbol validated |
| D6-TG-05 | P0 | 429 retry_after/timeout | Retry trong deadline |
| D6-POL-01 | P0 | Forbidden wording/icon scan | Không hàm ý BUY/SELL/LONG/SHORT |
| D6-SEC-01 | P0 | Token/chat ID/error URL logging | Không lộ secret |
| D6-ALT-01 | P1 | No-candidate vs technical failure | Heartbeat/alert khác nhau |

### Bằng chứng và cổng thoát

- Evidence: redacted Telegram snapshots; transition report; failure trace.
- Go khi: người dùng duyệt dry-run format; state chỉ commit sau full success.
- Regression: D0–D5.

## 10. Đợt 7 — Scheduler, resilience và observability

### Work packages

- W7.1: UTC scheduler, grace 10s, startup no-backfill.
- W7.2: Batch orchestrator/state machine và whole-batch deadline.
- W7.3: No-overlap/duplicate-as_of guard.
- W7.4: Partial failure policy, cancellation và admin cooldown.
- W7.5: Structured logs, rotation, counters và graceful shutdown.
- W7.6: End-to-end fault/load/soak harness.

### Test bắt buộc

| ID | Pri | Test | Expected |
|---|---|---|---|
| D7-SCH-01 | P0 | Trigger boundary/qua giờ/ngày | Trigger tại `as_of+10s` |
| D7-SCH-02 | P0 | Restart giữa window | Không backfill; chờ mốc kế tiếp |
| D7-IDM-01 | P0 | Hai trigger cùng as_of | Tối đa một send |
| D7-IDM-02 | P0 | Batch cũ còn chạy | Batch mới skipped overlap |
| D7-FLT-01 | P0 | exchangeInfo/ticker24h fail | Không normal report |
| D7-FLT-02 | P0 | Kline <90%, candidate enrichment fail | Outcome đúng policy |
| D7-FLT-03 | P0 | BTC/ETH context fail | Report với N/A |
| D7-DLN-01 | P0 | Deadline 50s | Cancel sạch; không late commit |
| D7-LOG-01 | P0 | Rotation 10MB×3/retention/redaction | Đúng policy |
| D7-SLO-01 | P1 | ≥500 symbol load | ≥99% batch <60s trong test profile |
| D7-SOAK-01 | P0 | Dry-run 24h | Không leak/duplicate/headroom breach |

### Bằng chứng và cổng thoát

- Evidence: fault matrix; duration/weight percentiles; memory/log chart; 24h soak report.
- Go khi: full regression pass, không P0/P1 failure, runbook được diễn tập.
- Regression: D0–D6.

## 11. Đợt 8 — Pilot, canary và production

### Work packages

- W8.1: Live smoke và reconciliation 30 snapshots.
- W8.2: Pilot dry-run/canary 3–7 ngày.
- W8.3: Threshold review bằng evidence, cập nhật config/docs nếu thay đổi.
- W8.4: Token rotation/rollback/outage rehearsal.
- W8.5: Production readiness review và controlled enablement.

### Test bắt buộc

| ID | Pri | Test | Expected |
|---|---|---|---|
| D8-LIVE-01 | P0 | 30 snapshot reconciliation | Công thức/timestamp/rank khớp |
| D8-LIVE-02 | P0 | Universe/gate audit | Không symbol sai scope/gate bypass |
| D8-PILOT-01 | P0 | 3–7 ngày pilot | Không duplicate; SLO/weight đạt |
| D8-CAN-01 | P0 | Canary Telegram | Format/link/state đúng |
| D8-OPS-01 | P0 | 429/418/Binance/Telegram outage | Runbook outcome đúng |
| D8-OPS-02 | P0 | Token rotation | Không leak, service hồi phục |
| D8-RBK-01 | P0 | Rollback | Service trở về version tốt, state reset đúng |
| D8-SEC-01 | P0 | Final secret/dependency/license scan | Pass |

### Bằng chứng và cổng thoát

- Evidence: reconciliation sheet, pilot report, canary evidence, approved config diff, release/rollback checklist.
- Production Go chỉ khi người dùng phê duyệt rõ ràng.
- Production No-Go nếu còn P0/P1 failure, SLO <99%, weight headroom vi phạm, secret exposure hoặc contract discrepancy.
- Regression: full suite D0–D7 + live smoke/canary/security.

## 12. Quy tắc quản lý lỗi test

| Loại lỗi | Hành động |
|---|---|
| P0 correctness/security | Dừng đợt, sửa và chạy full regression từ đợt gây lỗi |
| P1 reliability/operability | Không đóng đợt; có thể tiếp tục điều tra trong cùng đợt |
| Flaky test | Xem là failure; phải tìm nguyên nhân, không chỉ rerun đến pass |
| Live API transient | Giữ evidence; xác nhận bằng fixture + retry policy, không hạ tiêu chuẩn correctness |
| Spec discrepancy | Dừng code; cập nhật tài liệu/contract/fixture và xin duyệt nếu ảnh hưởng nghiệp vụ |

Không được xóa/skip test để vượt gate nếu chưa có quyết định tài liệu được duyệt.

## 13. Definition of Done chung cho mọi đợt

- Work packages trong scope hoàn tất; không lẫn scope đợt sau.
- Toàn bộ P0/P1 test của đợt pass và full regression trước đó pass.
- Lint/type/security/secret scan pass theo khả năng của đợt.
- Evidence được tạo và không chứa secret/raw history dài hạn.
- Tài liệu/API contract cập nhật nếu implementation phát hiện khác biệt.
- Không unresolved defect ảnh hưởng correctness, safety, security hoặc SLO.
- Có quyết định Go rõ ràng trước khi bắt đầu đợt kế tiếp.
