# Thiết kế kỹ thuật Rapid Move Alert

> **LEGACY — KHÔNG DÙNG CHO TRIỂN KHAI MỚI.** Cơ chế rolling 60s/EXTREME/CRITICAL đã bị thay thế bởi [đặc tả Short-Term Persistent Trend](14-short-term-trend-business-requirements.md). Cần viết technical design thay thế và được duyệt trước khi sửa code.

## 1. Trạng thái và phạm vi

Tài liệu này triển khai baseline nghiệp vụ `rapid-move-design-v1` đã duyệt ngày 2026-12-04. Đây là thiết kế, chưa phải source code. `Periodic Opportunity Report` hiện tại giữ nguyên REST-first, lịch 5 phút, Opportunity Score, Top 3 và state/streak.

Rapid Move Alert là subsystem độc lập trong cùng process:

- Binance public WebSocket chỉ dùng để phát hiện chuyển động sơ bộ.
- Binance public REST xác minh pending event trước khi gửi.
- Telegram alert dùng sender/redaction/retry chung nhưng có rate limit và state riêng.
- Không API key, account/order endpoint, database hoặc lưu tick/history dài hạn.
- Lỗi Rapid Move không được hủy, trì hoãn hoặc thay đổi periodic batch.

## 2. Kiến trúc logic

```text
Binance !miniTicker@arr
          │
          ▼
WebSocket Session ── parse/validate/order ──► Per-symbol Ring Buffer
          │                                      │
          │ connection health                    ▼
          └──────────────────────────────► Rolling-60s Detector
                                                 │ pending event
                                                 ▼
                                       Priority/Coalescing Queue
                                                 │ max 4
                                                 ▼
                                       REST Verification Worker
                                      ├─ universe membership/cache
                                      ├─ bookTicker: spread/notional
                                      └─ premiumIndex: mark/deviation
                                                 │ verified
                                                 ▼
                                      Rapid Alert State Machine
                                                 │ render
                                                 ▼
                                     Telegram Sender + Rate Cap
                                                 │ success only
                                                 ▼
                                        Atomic Rapid State Commit

Periodic Scheduler ─► existing REST pipeline ─► existing Top-3 state
       ▲                         │
       └──── priority budget ────┘
```

## 3. Module boundaries

| Module | Trách nhiệm | Không được làm |
|---|---|---|
| `rapid_ws_client` | Connect, ping/pong, reconnect, decode frames | Tính threshold, gọi Telegram |
| `rapid_event_parser` | Parse `E/s/c`, schema và universe validation | Default invalid thành 0 |
| `rapid_ring_buffer` | Giữ observation có giới hạn theo event time | Persist tick/history |
| `rapid_detector` | Rolling return, direction, level, confirmation | Gọi network |
| `rapid_queue` | Priority, coalesce, capacity 100 | Tạo task không giới hạn |
| `rapid_verifier` | REST book/premium gates, deadline và reason code | Thay đổi periodic score/state |
| `rapid_state` | Pending/alerted/cooldown/reset/upgrade | Commit trước Telegram success |
| `rapid_renderer` | HTML-safe alert độc lập | Wording LONG/SHORT/BUY/SELL |
| `rapid_coordinator` | Lifecycle, worker pool, isolation, counters | Chặn scheduler periodic |
| `resource_arbiter` | Ưu tiên periodic request budget | Cho rapid alert chiếm headroom periodic |

Adapter REST/Telegram hiện có được tái sử dụng qua interface; không copy client hoặc retry logic.

## 4. WebSocket session contract

### 4.1. Endpoint

- URL: `wss://fstream.binance.com/market/ws/!miniTicker@arr`.
- Stream: all-market mini ticker, update khoảng 1 giây và chỉ chứa symbol có thay đổi.
- Fields dùng: `E` event time milliseconds, `s` symbol, `c` last price.
- Không dùng 24h percent field làm Rapid Return; Rapid Return luôn tự tính từ ring buffer 60 giây.
- Chỉ accept symbol thuộc cached USDT/PERPETUAL/TRADING universe.

### 4.2. Connection lifecycle

- Chủ động rotate connection trước giới hạn 24 giờ, có jitter để tránh reconnect đúng mốc cố định.
- Phản hồi ping bằng pong theo WebSocket protocol; stale watchdog độc lập là 10 giây không có market event/health activity theo policy đã duyệt.
- Reconnect dùng exponential backoff có jitter, bounded tối đa; không tight loop.
- Sau reconnect: bỏ buffer cũ, reset pending confirmation và warm-up đủ 60 giây.
- Subscription/control traffic không vượt giới hạn message Binance; không spam SUBSCRIBE vì raw URL đã gắn stream.
- Host/origin/path allowlist cố định; không follow redirect sang origin khác.

## 5. Event normalization và ordering

`RapidPriceObservation`:

| Field | Type | Invariant |
|---|---|---|
| `symbol` | string | thuộc universe, canonical symbol |
| `event_time_ms` | int | dương, không future quá clock-skew policy |
| `price` | Decimal | finite, `>0` |
| `received_monotonic` | monotonic timestamp | chỉ cho age/latency, không tính return |

Quy tắc:

- Unknown extra field được bỏ qua; thiếu/null/sai type ở `E/s/c` làm record invalid.
- Duplicate `(symbol,event_time,price)` được bỏ qua.
- Event time nhỏ hơn hoặc bằng last accepted event time của symbol bị quarantine là out-of-order; không sửa lịch sử đã dùng.
- Một bad record chỉ ảnh hưởng symbol; invalid-record storm vượt ngưỡng làm subsystem degraded/reconnect.
- Unicode symbol được xử lý theo universe contract đã duyệt ở workstream chính; Rapid subsystem không tự mở rộng symbol policy.

## 6. Ring buffer và rolling 60 giây

Mỗi symbol có deque hữu hạn của observations, sort theo event time tăng dần. Retention tối đa `window + lateness margin`, mặc định 70 giây, đồng thời có hard item cap để tránh một symbol tạo memory không giới hạn.

Với current observation tại `t`:

1. `cutoff = t - 60,000ms`.
2. Reference là observation hợp lệ mới nhất có `event_time <= cutoff`.
3. Reference chỉ hợp lệ khi age so với cutoff nằm trong tolerance được fixture hóa; không dùng sample sau cutoff.
4. `return = (current.price-reference.price)/reference.price*100` bằng Decimal.
5. Nếu chưa có reference thì trạng thái `WARMING_UP`, không alert.

Do all-market stream chỉ push symbol thay đổi, không nội suy tick giả. Symbol không có sample đủ cũ không được cảnh báo dù current move lớn.

## 7. Detector và confirmation

Direction:

- `UP` nếu return dương.
- `DOWN` nếu return âm.
- Không event nếu `abs(return)<15%`.

Level:

- `EXTREME`: `15% <= abs(return) <20%`.
- `CRITICAL`: `abs(return)>=20%`.

Confirmation tracker theo `(symbol,direction)` yêu cầu ba accepted observations liên tiếp:

- cùng direction;
- mỗi observation vẫn đạt ít nhất threshold của pending level;
- event time tăng;
- nằm trong confirmation timeout ngắn;
- level có thể nâng từ EXTREME lên CRITICAL, không tự hạ pending level để lách confirmation.

Đổi chiều, rơi dưới threshold hoặc timeout làm reset confirmation. Detector chỉ emit immutable `RapidPendingEvent`; không mutate alert state.

## 8. Queue, priority và overload

- Capacity hard: 100 logical events.
- Coalesce key: `(symbol,direction,level)`; update giữ observation mới nhất và magnitude lớn nhất cần thiết cho audit counter.
- Priority: CRITICAL trước EXTREME; trong cùng level sort `abs(return)` giảm, event time tăng.
- Worker concurrency: 4.
- Khi đầy: coalesce trước, sau đó có thể evict EXTREME thấp nhất cho CRITICAL; nếu không thể thì drop và tăng counter theo reason.
- Không log raw tick hoặc toàn queue.

## 9. REST verification

Mỗi pending event có deadline riêng. Verification dùng public endpoints hiện có:

1. Universe cache còn hợp lệ và symbol vẫn USDT/PERPETUAL/TRADING.
2. BookTicker record hợp lệ/fresh:
   - spread `<=5 bps`;
   - top-book notional `>=10,000 USDT`.
3. PremiumIndex record hợp lệ/fresh:
   - mark `>0`;
   - `abs(last-mark)/mark*100 <=2%`.
4. Last price từ pending event không bị thay bằng REST last price; REST chỉ xác minh chất lượng.

Thiết kế implementation được phép chọn all-symbol snapshot cache ngắn hoặc per-symbol public request nếu tài liệu weight/latency chứng minh phù hợp. Dù chọn cách nào, phải:

- dùng shared governor và giữ tối thiểu periodic headroom;
- fail-closed khi 429/418/timeout/schema/stale;
- không retry vượt alert deadline;
- ưu tiên periodic batch khi hai pipeline cạnh tranh tài nguyên.

## 10. Rapid state machine

```text
IDLE
  └─ threshold ─► PENDING_EXTREME/PENDING_CRITICAL
                     ├─ verification fail/timeout ─► IDLE hoặc suppression window
                     └─ verified + send success ─► ALERTED_EXTREME/ALERTED_CRITICAL

ALERTED_EXTREME
  ├─ reaches CRITICAL + verified + send success ─► ALERTED_CRITICAL
  └─ otherwise ─► COOLDOWN

ALERTED_CRITICAL ─► COOLDOWN
COOLDOWN ── cooldown elapsed AND abs(return)<7% ─► IDLE
```

State key là `(symbol,direction)`. Opposite direction có state riêng nhưng vẫn chịu global Telegram cap. Projection/render là pure; commit chỉ sau Telegram success. Send fail giữ committed state cũ.

## 11. Telegram contract

Baseline alert đầu tiên bắt buộc:

- header, symbol, direction, level;
- rolling Return 60s và Return 30s nếu reference hợp lệ;
- Last, Mark, Spread, Top-book Notional;
- event time ICT/UTC, data age, Futures link;
- disclaimer trung lập.

Không chờ/hiển thị OI, Funding, Volume, RVOL hoặc Trade Activity trong baseline. Telegram cap toàn Rapid subsystem là 6 alert/phút. EXTREME→CRITICAL là một alert riêng nhưng vẫn tính vào cap.

## 12. Resource isolation và scheduling

- Periodic batch có priority cao hơn Rapid verification.
- Khi periodic batch bắt đầu, arbiter có thể tạm ngừng dequeue Rapid event mới; WebSocket ingestion/ring buffer vẫn bounded.
- Rapid verification không dùng hết request-weight headroom dự phòng của periodic pipeline.
- Telegram sender serialize send groups; periodic report không bị chen giữa multipart group.
- Rapid exception không propagate lên periodic scheduler; health báo riêng `rapid_ready/degraded` và `periodic_ready`.

## 13. Shutdown và observability

Graceful shutdown theo thứ tự:

1. Ngừng accept WebSocket events và dequeue mới.
2. Cancel/await verification workers trong deadline.
3. Không commit pending alert chưa send success.
4. Close WebSocket và shared clients đúng một lần.
5. Periodic service dùng lifecycle hiện có, không bị Rapid shutdown đóng shared resource sớm.

Counters tối thiểu: connection/reconnect, events valid/invalid/out-of-order, warm-up, threshold hits, confirmation reset, queue depth/coalesce/drop, verification outcome/reason, alert sent/failed/suppressed/upgraded, rate-cap hit, worker latency và resource-arbiter pause.

## 14. Configuration

Các biến đã duyệt nằm trong business requirements. Biến kỹ thuật bổ sung phải có default an toàn và validation:

- `RAPID_MOVE_ENABLED=false` mặc định khi mới phát hành.
- `RAPID_MOVE_WS_URL` production allowlist đúng routed market URL.
- reconnect min/max/jitter, rotation-before-24h, ring item cap, confirmation timeout và verification deadline.
- Bất kỳ URL override nào trong test chỉ được phép ở explicit test mode; production không cho arbitrary host.

## 15. Security và privacy

- WSS/HTTPS only, `trust_env=false`, không proxy môi trường ngoài policy.
- Không Binance API key; static endpoint allowlist mở rộng chỉ cho public WSS market route.
- Không log frame/payload đầy đủ, Telegram text, token/chat ID hoặc raw price history.
- Exception chain phải sanitize URL và secret trước log/admin alert.
- Buffer/state chỉ RAM, bounded và reset sau restart.

## 16. Definition of Ready cho code

- Tài liệu `10`, `11`, `12` review nhất quán với business baseline.
- WebSocket/API fixtures có source/date/schema metadata và không chứa secret.
- Dependency WebSocket được chọn, lock và security/license review ở R1.
- Không còn mâu thuẫn về rolling reference, reset condition, resource priority hoặc send/commit semantics.
- R1 chỉ được bắt đầu sau review tài liệu; production enablement vẫn cần R4 pilot/phê duyệt riêng.
