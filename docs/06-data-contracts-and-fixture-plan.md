# Hợp đồng dữ liệu nội bộ và kế hoạch fixture

## 1. Mục đích

Tài liệu này nối API payload với domain model, reason code và test artifact. Nó ngăn business logic phụ thuộc trực tiếp vào shape JSON/tuple của Binance.

## 2. Quy tắc normalize chung

- Timestamp: integer milliseconds UTC; reject boolean, fractional hoặc negative.
- Numeric string: parse Decimal; reject blank, NaN, Infinity, locale comma và scientific notation nếu parser policy chưa duyệt.
- Integer count: integer ≥0; không round decimal.
- Symbol: uppercase, thuộc universe; unknown symbol bị bỏ qua trong all-symbol response.
- Unknown extra field: cho phép và bỏ qua.
- Missing/null field bắt buộc: contract error cho record.
- Không default missing metric thành 0.
- Parser lỗi một all-symbol record chỉ loại record nếu coverage vẫn đạt policy; lỗi làm map universe không đáng tin thì fail dependency.

## 3. Mapping API → domain

| API field | Domain field | Type | Validation |
|---|---|---|---|
| time.serverTime | server time | int ms | >0 |
| exchangeInfo.symbol | symbol | string | universe rules |
| ticker24h.quoteVolume | quote volume 24h | Decimal | ≥0 |
| kline[0] | open time | int ms | minute aligned |
| kline[1..4] | OHLC | Decimal | >0, OHLC consistent |
| kline[6] | close time | int ms | open+59,999ms expected |
| kline[7] | quote volume | Decimal | ≥0 |
| kline[8] | trade count | int | ≥0 |
| book.bidPrice/askPrice | best prices | Decimal | >0, ask≥bid |
| book.bidQty/askQty | best quantities | Decimal | >0 |
| book.time | snapshot time | int ms | fresh |
| premium.markPrice/indexPrice | prices | Decimal | >0 |
| premium.lastFundingRate | funding fraction | Decimal | finite |
| premium.time | snapshot time | int ms | fresh |
| oi.sumOpenInterestValue | OI value | Decimal | current ≥0; prior >0 |
| oi.timestamp | period end | int ms | correct 5m boundary |

## 4. Derived domain contracts

### Candle series

- Exactly 65 records sorted ascending.
- `openTime[i+1]-openTime[i]=60,000ms`.
- Final five opens equal `as_of-5m ... as_of-1m`.
- Previous 60 records split into 12 non-overlapping 5m windows.
- Current window never appears in baseline median.

### Universe record

Một record chỉ vào percentile universe khi có valid candle metrics, volume/trade gates, fresh valid book snapshot và spread ≤5 bps. Tập này là denominator chung cho Swing/RVOL/Activity percentiles và market breadth.

### Enriched candidate

Phải có premium snapshot và two-point OI window hợp lệ. Enrichment failure loại candidate; không backfill hạng 21 trong version đầu.

### Ranked candidate

Phải có đầy đủ display fields, Opportunity Score ≥ threshold, deterministic rank và Futures link tạo từ symbol validated.

## 5. Reason-code taxonomy

| Nhóm | Reason code mẫu |
|---|---|
| Universe | `NON_USDT`, `NON_PERPETUAL`, `NOT_TRADING` |
| 24h liquidity | `LOW_24H_QUOTE_VOLUME`, `MISSING_24H_TICKER` |
| Candle | `KLINE_REQUEST_FAILED`, `INSUFFICIENT_CANDLE_HISTORY`, `CANDLE_GAP`, `DUPLICATE_OPEN_TIME`, `FUTURE_OR_OPEN_CANDLE`, `INVALID_OHLC`, `INVALID_LOW` |
| 5m liquidity | `LOW_5M_QUOTE_VOLUME`, `LOW_5M_TRADE_COUNT`, `INVALID_BASELINE` |
| Book | `MISSING_BOOK`, `STALE_BOOK`, `INVALID_BOOK`, `SPREAD_TOO_WIDE`, `LOW_TOP_BOOK_NOTIONAL` |
| Premium | `MISSING_PREMIUM`, `STALE_PREMIUM`, `INVALID_MARK_OR_INDEX` |
| OI | `MISSING_OI_PRIOR`, `MISSING_OI_CURRENT`, `STALE_OI`, `MISALIGNED_OI`, `DUPLICATE_OI_TIMESTAMP`, `INVALID_OI_PRIOR` |
| Score | `BELOW_MIN_OPPORTUNITY_SCORE` |
| Batch | `CORE_DEPENDENCY_FAILED`, `KLINE_COVERAGE_BELOW_90`, `RATE_LIMITED`, `BANNED_418`, `BATCH_DEADLINE`, `TELEGRAM_FAILED` |

Reason code là stable machine-readable value; human message có thể thay đổi. Không dùng reason code để phát tín hiệu giao dịch.

## 6. Fixture layout dự kiến

Chưa tạo fixture trong giai đoạn tài liệu. Khi Đợt 2 bắt đầu, cấu trúc đề xuất:

```text
tests/fixtures/
  binance/
    time/
    exchange_info/
    ticker_24h/
    klines/
    book_ticker/
    premium_index/
    open_interest_hist/
  telegram/
  golden/
  manifests/
```

Mỗi fixture có metadata sidecar hoặc header tương đương:

- Endpoint ID và official-doc URL.
- Captured/generated timestamp UTC.
- Request params đã redacted.
- Expected validity/reason code.
- Synthetic hay public live capture.
- Không token, chat ID, cookie, IP hoặc full response headers nhạy cảm.

## 7. Fixture matrix tối thiểu

| Resource | Success | Invalid/failure fixtures |
|---|---|---|
| Server time | valid millis | missing, string, negative, clock skew |
| Exchange info | mixed symbol types | missing fields, new unknown field, empty universe |
| Ticker 24h | all-symbol map | low/equal/high boundary, malformed numeric, missing symbol |
| Kline | exactly 65 closed | 64, 66, gap, duplicate, future, open, Low=0, invalid OHLC, median=0 |
| Book ticker | fresh valid | stale, crossed, zero qty, spread 4.99/5/5.01 bps |
| Premium | fresh mark/index/funding | stale, missing funding, zero index, unknown field |
| OI history | two aligned periods | missing prior/current, unordered, duplicate, gap, prior=0, stale |
| Telegram | `ok=true` Message | 400 parse error, 429 retry_after, timeout, partial multi-part send |

## 8. Golden scenario bundles

### G01 — Formula guard

Open khác Low rõ rệt để expected Swing chỉ đúng khi chia `min Low`; đồng thời kiểm tra Position 5m và Return hướng.

### G02 — Percentile edge cases

N=1, N=2, all ties, mixed ties, shuffled input, quiet universe và single extreme outlier.

### G03 — Top 15 + Top 5

Ít nhất 25 symbol; có một Swing outlier có Preliminary Score ngoài Top 15 nhưng phải vào supplemental five; có overlap/tie để chứng minh dedupe và deterministic order.

### G04 — Full ranking

20 enriched candidates với OI/book/premium khác nhau; expected component/final score và output 3 candidate.

### G05 — No-candidate heartbeat

Batch dependencies hợp lệ nhưng tất cả candidate trượt gates; expected success heartbeat, không technical alert.

### G06 — State sequence

Nhiều batch tạo `#3 NEW×1 → #2 UP×2 → #1 UP×3 → #1 HOLD×4`, sau đó rời/quay lại; có Telegram failure giữa chuỗi để chứng minh no commit.

### G07 — Market breadth

Bao gồm positive/negative/zero Return, BTC/ETH missing độc lập, exact median và RVOL threshold `>2` chứ không `>=2`.

## 9. Property invariants

- Swing ≥0 khi input hợp lệ.
- Position 5m ∈ `[0,100]`.
- Percentile/component/final score ∈ `[0,100]`.
- Đảo input không đổi symbol→metric/score và final order.
- Tăng spread trong khi mọi thứ khác giữ nguyên không làm Execution Quality tăng.
- Tăng absolute OI change không làm OI Activity rank giảm nếu tập còn lại giữ nguyên.
- Output candidate count ∈ `[0,3]`; enrichment selection count ∈ `[0,20]`.
- Không candidate nào trượt hard gate xuất hiện trong report.

## 10. Live reconciliation record

Pilot cần ít nhất 30 snapshot records. Mỗi record chỉ giữ ngắn hạn cho review rồi xóa theo policy, gồm:

- `as_of`, symbol và endpoint timestamps.
- Raw values cần thiết đã trích xuất, không toàn payload.
- Expected và actual metrics/score/rank.
- Request weight/latency.
- Reviewer outcome và discrepancy reason.

Không chứa Telegram secret/chat ID hoặc account/trading data.

## 11. Contract verification gate

Artifact chỉ đạt khi:

- Parse được và fixture metadata đầy đủ.
- Success examples khớp domain contract.
- Failure examples dẫn tới đúng reason code/policy.
- Unknown extra field không làm vỡ parser.
- Missing required field không bị default.
- Official-doc URL và ngày xác minh còn hợp lệ.
