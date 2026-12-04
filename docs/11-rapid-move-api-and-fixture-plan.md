# Rapid Move Alert — API contract và kế hoạch fixture

> **LEGACY — KHÔNG DÙNG CHO TRIỂN KHAI MỚI.** API/fixture plan này mô tả detector rolling 60s. Kế hoạch Short-Term Persistent Trend phải được xây mới theo [đặc tả nghiệp vụ hiện hành](14-short-term-trend-business-requirements.md).

## 1. Nguồn sự thật và ngày xác minh

Ngày xác minh: **2026-12-04**. Chỉ dùng tài liệu Binance/Telegram chính thức:

- [USDⓈ-M WebSocket market streams](https://developers.binance.com/en/docs/products/derivatives-trading-usds-futures/websocket-market-streams/Connect)
- [WebSocket routed URL migration](https://developers.binance.com/en/docs/products/derivatives-trading-usds-futures/websocket-market-streams/Important-WebSocket-Change-Notice)
- [Live subscribe/unsubscribe](https://developers.binance.com/en/docs/products/derivatives-trading-usds-futures/websocket-market-streams/Live-Subscribing-Unsubscribing-to-streams)
- [USDⓈ-M REST market data](https://developers.binance.com/en/docs/catalog/core-trading-derivatives-trading-usd-s-m-futures/api/rest-api/market-data)
- [Telegram Bot API](https://core.telegram.org/bots/api)

Nếu contract/changelog thay đổi, dừng implementation, cập nhật fixture và tài liệu trước code. Không suy contract USDⓈ-M từ Spot, COIN-M hoặc SDK không chính thức.

## 2. Resource inventory

| ID | Resource | Mục đích | Auth/weight |
|---|---|---|---|
| W01 | `wss://fstream.binance.com/market/ws/!miniTicker@arr` | Detection all-market | Public; không REST weight |
| B02 | `GET /fapi/v1/exchangeInfo` | Universe/cache/rate limit | Public; catalog hiện có |
| B05 | `GET /fapi/v1/ticker/bookTicker` | Spread/top-book verification | Public; catalog hiện có |
| B06 | `GET /fapi/v1/premiumIndex` | Mark/deviation verification | Public; catalog hiện có |
| T01 | Telegram `sendMessage` | Rapid alert delivery | Bot token; retry/rate policy hiện có |

Không thêm trade/account/user-data stream hoặc endpoint yêu cầu API key.

## 3. W01 payload contract

All-market payload là JSON array; chỉ symbol thay đổi có thể xuất hiện.

| Field | Domain | Type/validation | Dùng |
|---|---|---|---|
| `e` | event type | string; expected mini-ticker type | contract check |
| `E` | event time | integer ms, positive, plausible | ordering/rolling |
| `s` | symbol | string, thuộc universe | key |
| `c` | last price | Decimal string, finite `>0` | current price |
| `o/h/l/v/q` | 24h stats | shape-tolerant | không dùng detection |

Parser policy:

- Array root bắt buộc; malformed frame không được partial-parse mơ hồ.
- Unknown top-level/record field được bỏ qua.
- Một record malformed bị quarantine; frame-wide invalid JSON làm connection error counter.
- Duplicate/out-of-order xử lý ở event normalizer, không trong JSON parser.
- Không dùng `P`/24h change làm Rapid Return.
- Numeric scientific notation/Unicode symbol policy phải nhất quán domain parser hiện tại; discrepancy là spec change.

## 4. WebSocket connection contract

- Routed `/market` URL bắt buộc; legacy root URL không được allowlist.
- Raw stream không có combined wrapper. Nếu test combined mode thì fixture phải có wrapper riêng và parser mode explicit.
- Kết nối có thể bị ngắt ở mốc 24 giờ; client phải rotate/reconnect.
- Server ping/pong và incoming-control-message limits phải được tôn trọng.
- TLS/origin/path mismatch, redirect hoặc certificate error fail-closed.
- Không dùng environment proxy mặc định.

## 5. REST verification contracts

Tái sử dụng parser B02/B05/B06 hiện có, nhưng Rapid verifier có gate riêng:

| Check | Formula/threshold | Failure reason |
|---|---|---|
| Universe | USDT/PERPETUAL/TRADING | `RAPID_SYMBOL_OUT_OF_SCOPE` |
| Book freshness | age theo receive/synchronized time | `RAPID_STALE_BOOK` |
| Spread | `<=5 bps` | `RAPID_SPREAD_TOO_WIDE` |
| Top-book | `min(bid*bidQty,ask*askQty)>=10000` | `RAPID_LOW_TOP_BOOK_NOTIONAL` |
| Premium freshness | mark snapshot fresh | `RAPID_STALE_MARK` |
| Last–Mark | `abs(last-mark)/mark*100<=2` | `RAPID_LAST_MARK_DIVERGENCE` |

Timeout, 429, 418, 5xx exhausted, malformed response và missing symbol không được chuyển thành verified. Không default field thành 0.

## 6. Telegram T01 contract

Tái sử dụng sender HTML hiện có:

- success chỉ khi HTTP/API `ok=true`;
- commit Rapid state sau toàn bộ message success;
- token/chat ID/URL token không xuất hiện trong output, exception chain hoặc log;
- 429 dùng `retry_after` trong rapid deadline và global alert cap;
- partial/malformed/timeout không commit state;
- Rapid send không chen vào multipart periodic report.

## 7. Domain contracts

### `RapidPriceObservation`

`symbol`, `event_time_ms`, `price`, `received_monotonic`; immutable và validated.

### `RapidWindowEvaluation`

`current`, `reference_60s`, optional `reference_30s`, signed returns, direction, level. Không tồn tại nếu thiếu reference hợp lệ.

### `RapidPendingEvent`

Symbol/direction/level, current/reference prices và times, confirmation evidence, immutable queue priority. Không chứa raw frame.

### `RapidVerification`

Book/premium normalized fields, spread, top-book, Last–Mark deviation, evaluated/received time và terminal reason.

### `RapidCommittedState`

Key `(symbol,direction)`, sent level/time, cooldown deadline, reset-seen flag. Chỉ tạo sau Telegram success.

## 8. Reason-code taxonomy

| Nhóm | Reason codes |
|---|---|
| WS contract | `RAPID_INVALID_FRAME`, `RAPID_INVALID_RECORD`, `RAPID_UNKNOWN_SYMBOL`, `RAPID_INVALID_PRICE`, `RAPID_INVALID_EVENT_TIME` |
| Ordering/window | `RAPID_DUPLICATE_EVENT`, `RAPID_OUT_OF_ORDER`, `RAPID_FUTURE_EVENT`, `RAPID_WS_STALE`, `RAPID_WARMING_UP`, `RAPID_REFERENCE_MISSING` |
| Detection | `RAPID_BELOW_THRESHOLD`, `RAPID_CONFIRMATION_RESET`, `RAPID_CONFIRMATION_TIMEOUT` |
| Queue | `RAPID_COALESCED`, `RAPID_QUEUE_FULL`, `RAPID_EVICTED_FOR_CRITICAL` |
| Verification | six gate codes ở mục 5, thêm `RAPID_VERIFY_TIMEOUT`, `RAPID_RATE_LIMITED`, `RAPID_BANNED_418`, `RAPID_SCHEMA_MISMATCH` |
| State/send | `RAPID_DUPLICATE_SUPPRESSED`, `RAPID_COOLDOWN`, `RAPID_GLOBAL_RATE_CAP`, `RAPID_TELEGRAM_FAILED`, `RAPID_STALE_PROJECTION` |

Reason code stable/machine-readable; message người dùng không dùng reason code như tín hiệu giao dịch.

## 9. Fixture layout

```text
tests/fixtures/rapid_move/
  websocket/
    frames/
    connection/
  windows/
  verification/
    book/
    premium/
  telegram/
  golden/
  manifests/
```

Mỗi fixture có metadata: source URL, verified/captured UTC, synthetic/live, schema revision, expected validity/reason và redacted request. Không lưu token, chat ID, cookie, IP hoặc raw live history dài hạn.

## 10. Fixture matrix

| ID | Fixture | Expected |
|---|---|---|
| RM-F01 | Valid W01 array, extra fields | Parse accepted records |
| RM-F02 | Missing/sai `E/s/c`, NaN/0/negative | Record rejected |
| RM-F03 | Duplicate/out-of-order/future event | Correct reason; no buffer corruption |
| RM-F04 | Sparse symbol updates | No interpolation; reference rule exact |
| RM-F05 | Disconnect/ping/24h rotation | Reconnect, buffer reset, warm-up |
| RM-F06 | Book 4.99/5.00/5.01 bps | Pass/pass/fail |
| RM-F07 | Top-book 9999.99/10000/10000.01 | Fail/pass/pass |
| RM-F08 | Last–Mark 1.999/2.000/2.001% | Pass/pass/fail |
| RM-F09 | REST stale/missing/429/418/timeout | No alert, exact reason |
| RM-F10 | Telegram success/429/timeout/partial | Commit only success |

## 11. Golden scenarios

### RM-G01 — Symmetric thresholds

Up/down `14.999/15.000/15.001/19.999/20.000/20.001%`; expected direction/level exactly symmetric.

### RM-G02 — Rolling event-time boundary

Events straddle candle/minute boundaries; reference chosen at/before `t-60s`, never after. Include sparse stream and no-reference case.

### RM-G03 — Three-update confirmation

One-tick spike resets; three same-direction updates pass; direction flip and timeout reset; EXTREME pending can upgrade CRITICAL.

### RM-G04 — Cooldown/reset/upgrade

One EXTREME send, duplicate suppressed, one CRITICAL upgrade, cooldown plus `<7%` reset, re-arm and opposite direction.

### RM-G05 — Verification gates

Valid move fails each gate independently; only all-valid snapshot produces renderable alert.

### RM-G06 — Isolation

WebSocket/reconnect/queue storm/REST failure/Telegram failure occur while periodic trigger runs; periodic result, score, state, schedule and send group remain unchanged.

### RM-G07 — Overload priority

Queue 100 with coalescing; CRITICAL evicts lowest EXTREME deterministically; tasks/memory bounded; counters exact.

### RM-G08 — Renderer/content

Increase/decrease alerts, Unicode/HTML escaping, length, timestamp, link, forbidden wording and no slow optional fields.

## 12. Property/model invariants

- Same absolute path with opposite sign produces mirrored level/confirmation behavior.
- Reference event time never exceeds cutoff.
- Buffer item count/memory stays bounded independent of runtime duration.
- Input order corruption/out-of-order events cannot change prior committed window.
- At most one alert per `(symbol,direction,level)` during cooldown, except approved upgrade.
- No verification failure can produce state commit.
- Rapid workload cannot reduce reserved periodic request headroom below policy.
- Restart/reconnect cannot emit before complete warm-up.

## 13. Live reconciliation plan

R4 cần tối thiểu:

- 30 rolling-window samples đối chiếu event time/reference/return bằng capture ngắn hạn đã redacted;
- forced disconnect/reconnect và 24h rotation rehearsal;
- threshold simulation/replay, không chờ thị trường thật tăng 15–20%;
- canary Telegram test chat cho success/failure/cooldown;
- alert-storm load với synthetic frames;
- xác nhận periodic reports vẫn đúng lịch trong cùng soak.

Live capture chỉ giữ đủ lâu để review rồi xóa theo retention; không trở thành market-history store.

## 14. Contract gate

Artifact đạt khi parser/fixtures/goldens/reason codes khớp tài liệu, source/date metadata đầy đủ, unknown fields tolerated, missing required fields fail-closed, security scan sạch và không có endpoint ngoài allowlist.
