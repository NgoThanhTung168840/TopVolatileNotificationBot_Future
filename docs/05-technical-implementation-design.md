# Thiết kế triển khai kỹ thuật chi tiết

## 1. Trạng thái tài liệu

Đây là thiết kế implementation, chưa phải source code. Các quyết định nghiệp vụ trong `01-business-requirements.md` là authoritative. API contract nằm ở `04-api-resource-catalog.md`. Nếu có mâu thuẫn, dừng và sửa tài liệu trước khi triển khai.

## 2. Baseline kỹ thuật đề xuất

Các lựa chọn sau cần người dùng duyệt ở cổng Đợt 0:

| Hạng mục | Đề xuất | Lý do |
|---|---|---|
| Runtime | Python 3.12+ | Phù hợp project hiện tại, async HTTP và decimal tốt |
| HTTP | Client async có pool/timeout rõ ràng | Cần concurrency giới hạn và deadline toàn batch |
| Numeric | `Decimal` cho giá/volume/rate; float chỉ cho percentile sau validation | Tránh sai số tiền tệ và threshold boundary |
| Config | Environment → typed settings, fail-fast | Không commit secret; validation tập trung |
| Scheduler | Một process, UTC-aligned loop + monotonic wait | Không cần distributed scheduler/database |
| State | In-memory immutable snapshot | Đúng yêu cầu reset sau restart |
| Logging | Structured operational log | Redaction, latency và request-weight metrics |
| Test | Unit/property/golden/contract/fault/load | Phù hợp delivery plan |

Không pin package/version trong giai đoạn tài liệu. Version chỉ được chọn và lock ở Đợt 1 sau khi kiểm tra compatibility/security.

## 3. Kiến trúc logic

```text
Scheduler
   │ trigger(as_of)
   ▼
Batch Orchestrator ────────────────┐
   │                               │
   ├─ Time + Universe Provider     │
   ├─ 24h Liquidity Provider       │
   ├─ Kline Collector              │  Binance Public REST
   ├─ Book/Premium Snapshot        │
   └─ OI Provider                  │
   │                               │
   ▼                               │
Validation & Normalization ◄───────┘
   ▼
Metric Engine → Universe Percentiles → Top 15 + 5 Selector
   ▼
Enrichment Validator → Opportunity Scorer → Top 3
   ▼
Market Context + State Projection
   ▼
Telegram Renderer → Telegram Sender
                         │ success
                         ▼
                  In-memory State Commit
```

Không module nào được phép gọi account/order API. Network access chỉ đi qua hai adapter: Binance public REST và Telegram Bot API.

## 4. Ranh giới module

| Module | Trách nhiệm | Không được làm |
|---|---|---|
| `config` | Parse/validate environment, defaults | Gọi network |
| `clock_scheduler` | Tính next `as_of`, grace, no-overlap | Tính metrics |
| `binance_client` | HTTP, retry, headers, schema boundary | Xếp hạng |
| `universe` | Filter exchangeInfo, TTL cache | Giữ history lâu dài |
| `collector` | Fan-out kline, all-symbol snapshots, OI | Nội suy dữ liệu |
| `normalizer` | Parse numeric string/timestamp thành domain value | Default invalid thành 0 |
| `quality_gate` | Candle/freshness/liquidity gates, reason code | Thay đổi score |
| `metrics` | Swing/Return/Position/RVOL/Activity/breadth | I/O |
| `percentile` | Average-rank và deterministic ordering | I/O |
| `selector` | Top 15 composite + Top 5 Swing | Gọi enrichment |
| `scorer` | Component và Opportunity Score | Bypass hard gate |
| `state` | Project/commit NEW/UP/DOWN/HOLD/streak | Commit trước Telegram success |
| `renderer` | HTML-safe report/heartbeat/admin alert | Chứa token/chat ID |
| `telegram_client` | Send/retry/partial-send result | Thay đổi rank/state trực tiếp |
| `observability` | Redacted logs/counters/timers | Raw payload/report persistence |

Tên package thực tế có thể thay đổi, nhưng boundary phải giữ.

## 5. Domain model tối thiểu

| Model | Field chính | Invariant |
|---|---|---|
| `BatchWindow` | `window_start`, `as_of`, `triggered_at` | UTC; duration 5m |
| `SymbolSpec` | symbol, quote asset, contract type, status | USDT/PERPETUAL/TRADING |
| `Candle1m` | open/close time, OHLC, quote volume, trades | 1m closed, OHLC valid |
| `CandleSeries65` | symbol, ordered candles | đúng 65, continuous |
| `CandleMetrics` | swings, return, position, volume, rvol, activity | finite/valid |
| `BookSnapshot` | bid/ask price/qty, exchange time, received time | positive, non-crossed, fresh |
| `PremiumSnapshot` | mark/index/funding/time | positive mark/index, fresh |
| `OIWindow` | prior/current value và timestamps | adjacent periods, prior >0 |
| `UniversePercentiles` | swing/rvol/activity percentiles | mỗi value `[0,100]` |
| `EnrichedCandidate` | candle metrics + book/premium/OI | không missing required field |
| `ScoreBreakdown` | 5 components + final | `[0,100]`, full precision |
| `RankedCandidate` | opportunity rank, swing rank, state projection | rank unique/deterministic |
| `CommittedState` | symbol→previous rank/streak, last as_of | chỉ từ successful send |
| `BatchResult` | status, counts, candidates, reasons, timing | một terminal status |

Domain model không giữ raw response sau khi normalize xong, trừ fixture trong test repository.

## 6. Batch state machine

```text
SCHEDULED
  → ACQUIRING_CORE
  → ACQUIRING_KLINES
  → VALIDATING_UNIVERSE
  → SELECTING_TOP20
  → ENRICHING
  → SCORING
  → RENDERING
  → SENDING
  → COMMITTED
```

Terminal alternatives:

- `SUCCESS_REPORTED`: gửi normal report và commit state.
- `SUCCESS_HEARTBEAT`: batch hợp lệ, không candidate; gửi heartbeat và commit empty Top-3 state.
- `FAILED_TECHNICAL`: không normal report; không commit; admin alert best-effort.
- `FAILED_TELEGRAM`: report chưa được xác nhận đầy đủ; không commit.
- `SKIPPED_OVERLAP`: batch trước còn chạy; log/counter, không tạo report thứ hai.
- `SKIPPED_DUPLICATE_AS_OF`: đã send thành công `as_of` trong process; không gửi lại.

Vì không persist state, restart có thể gửi lại một `as_of` nếu process khởi động trong cùng cửa sổ. Scheduler startup phải mặc định chờ mốc kế tiếp thay vì backfill để giảm duplicate ngoài process.

## 7. Trình tự batch chi tiết

### Phase A — Window và core resources

1. Acquire single-process batch lock.
2. Call server time; derive clock skew và xác nhận requested `as_of`.
3. Load exchangeInfo cache; refresh khi expired.
4. Validate REQUEST_WEIGHT limit/headroom.
5. Call all-symbol ticker 24h; filter `MIN_24H_QUOTE_VOLUME`.

Nếu A thất bại, kết thúc `FAILED_TECHNICAL`.

### Phase B — Kline fan-out

1. Partition symbol thành batch 25; semaphore concurrency 8.
2. Request `limit=65`, `endTime=as_of-1ms`.
3. Validate/normalize từng series; ghi rejection reason, không raw payload log.
4. Nếu success ratio `<90%`, fail batch.
5. Tính candle metrics; áp dụng 5m volume/trade/candle gates.

### Phase C — Execution snapshot và universe scoring

1. Fetch all-symbol bookTicker một lần.
2. Map theo symbol; validate freshness/spread/top-book.
3. Loại symbol trượt spread/snapshot gate.
4. Tính universe percentile và market breadth trên tập còn lại.
5. Chọn Top 15 composite + Top 5 Swing.

### Phase D — Enrichment

1. Fetch premiumIndex all-symbol một lần; map Top 20.
2. Fan-out OI tối đa 20 với cùng HTTP concurrency budget.
3. Validate premium/OI alignment/freshness.
4. Candidate lỗi enrichment bị loại; không bổ sung lại từ hạng 21 trong phiên bản đầu để giữ selection deterministic.

### Phase E — Scoring và presentation

1. Tính enriched percentiles, component và final score.
2. Áp dụng `MIN_OPPORTUNITY_SCORE`; rank tối đa Top 3.
3. Project state/streak nhưng chưa commit.
4. Render normal report hoặc success heartbeat.
5. Send toàn bộ message parts.
6. Chỉ khi mọi part success: atomically replace state bằng Top 3 mới và last successful `as_of`.

## 8. Concurrency, deadline và cancellation

- Whole-batch deadline: 50 giây từ trigger; mục tiêu report trong 60 giây.
- Mỗi request timeout 5 giây bao gồm connect/read/write/pool theo khả năng client.
- Semaphore chung tối đa 8 outbound Binance requests; Telegram send tuần tự để giữ order part.
- Khi deadline còn ít hơn request timeout + backoff tối thiểu, không bắt đầu retry mới.
- 429 đóng gate phát request mới, đọc `Retry-After`; 418 cancel toàn bộ pending Binance tasks.
- Cancellation phải await/close response/client sạch; không để background task cập nhật batch đã terminal.

## 9. Request-weight governor

Governor nhận:

- Limit `REQUEST_WEIGHT` từ exchangeInfo.
- Documented weight theo endpoint catalog.
- Header weight đáng tin từ response; ngoại lệ bookTicker all-symbol dùng documented weight.
- Projected remaining calls và retry reserve.

Trước mỗi call, governor kiểm tra projected consumption còn ít nhất 25% headroom. Nếu không, giảm concurrency/không retry hoặc fail batch rõ ràng. Weight là theo IP nên phải tính cả workload khác trên cùng host nếu có; khuyến nghị host/IP riêng cho bot khi production.

## 10. Precision, ranking và deterministic behavior

- Parse price/volume/rate bằng Decimal; không dùng binary float để so threshold.
- Percentile có thể dùng rational/decimal hoặc float có test tolerance cố định.
- Rank/sort luôn có full tie-break cuối là symbol tăng dần.
- Final score không round trước sort; renderer mới round.
- Input array order từ Binance không được ảnh hưởng output.
- Tất cả timestamp là integer milliseconds UTC trong domain; timezone chỉ tại renderer.

## 11. Configuration contract

Ngoài default đã chốt trong tài liệu nghiệp vụ, implementation cần nhóm biến:

| Nhóm | Biến |
|---|---|
| Binance | `BINANCE_FAPI_BASE_URL`, `EXCHANGE_INFO_TTL_SECONDS` |
| Telegram secret | `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID`, `TELEGRAM_ADMIN_CHAT_ID` tùy chọn |
| Scheduling | `REPORT_GRACE_SECONDS`, `DISPLAY_TIMEZONE` |
| Gates | Toàn bộ `MIN_*`, `MAX_SPREAD_BPS`, stale tolerances |
| HTTP | `HTTP_CONCURRENCY`, `KLINE_BATCH_SIZE`, `REQUEST_TIMEOUT_SECONDS`, `BATCH_TIMEOUT_SECONDS`, `MAX_RETRIES` |
| Logging | `LOG_LEVEL`, `FILE_LOG_ENABLED`, size/count/retention |
| Modes | `DRY_RUN`, `TELEGRAM_ENABLED`, `ADMIN_ALERT_COOLDOWN_SECONDS` |

Startup fail-fast nếu secret bắt buộc thiếu khi `TELEGRAM_ENABLED=true`, threshold âm, `TOP_N>PRELIMINARY_TOP_N`, timeout không hợp lệ hoặc timezone không tồn tại. Không có biến Binance API key.

## 12. Observability

### Structured events

- `batch_started`, `batch_completed`, `batch_failed`, `batch_skipped`.
- `http_request_completed` với endpoint ID/status/latency/attempt/weight.
- `universe_filtered` với count từng gate, không list payload dài.
- `candidate_rejected` với symbol/reason code; chỉ log ngắn hạn.
- `telegram_send_completed/failed` không chứa message/token/chat ID.

### Counters/timers

- Batch duration/success/failure/overlap/duplicate.
- HTTP status/retry/429/418 và request weight.
- Universe count qua từng gate; kline success ratio.
- Candidate count 0/1/2/3; Telegram latency/failure.

Không yêu cầu metrics backend ở phiên bản đầu; counters có thể xuất operational log và reset khi restart.

## 13. Security và dependency policy

- HTTPS only; production base URL allowlist cố định.
- Token chỉ từ environment/secret manager; redaction cả URL và exception text.
- Không serialize config object chứa secret.
- Dependency ít nhất có thể, lockfile bắt buộc, vulnerability/license scan trước release.
- Không chạy dynamic code từ Binance/Telegram response.
- Link Futures chỉ tạo từ symbol đã qua allowlist `^[A-Z0-9_]+$` và thuộc universe.

## 14. Deployment model

Baseline là một long-running process, một instance active. Không chạy nhiều replica vì state/idempotency chỉ trong RAM. Nếu sau này cần high availability/multi-replica thì phải mở change request vì sẽ cần distributed lock/persistent idempotency, trái scope hiện tại.

Process cần:

- Auto-restart với bounded restart policy.
- Graceful shutdown: không nhận batch mới; cho batch hiện tại hoàn tất trong deadline hoặc cancel; không commit state nếu send chưa success.
- Clock synchronization ở host.
- Egress HTTPS tới `fapi.binance.com`, `api.telegram.org`; không inbound port bắt buộc.
- File log tùy chọn theo retention đã duyệt.

## 15. Definition of ready cho implementation

- Ba tài liệu nghiệp vụ/plan/checklist được duyệt.
- API catalog được xác minh lại và fixture collection plan được duyệt.
- Baseline runtime/dependency/deployment được chọn.
- Telegram bot/chat test đã được người dùng cung cấp qua secret channel, không đưa vào chat/repo.
- Không còn quyết định mở ảnh hưởng domain model, batch phases hoặc failure semantics.
