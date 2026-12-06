# Danh mục tài nguyên API và nguồn sự thật

## 1. Mục đích

Tài liệu này là catalog tài nguyên bên ngoài cần cho implementation. Nó không thay thế tài liệu nhà cung cấp. Khi tài liệu cục bộ mâu thuẫn với tài liệu chính thức hiện hành, phải dừng triển khai, ghi nhận thay đổi và cập nhật contract/golden fixtures trước.

Ngày xác minh: **2026-12-06**. Thị trường: **Binance USDⓈ-M Futures**. Base URL production: `https://fapi.binance.com`.

## 2. Nguồn sự thật

| Tài nguyên | URL chính thức | Mục đích |
|---|---|---|
| USDⓈ-M REST market data | https://developers.binance.com/en/docs/catalog/core-trading-derivatives-trading-usd-s-m-futures/api/rest-api/market-data | Endpoint, field, parameter, weight |
| Binance introduction/reliability | https://developers.binance.com/en/docs/introduction | Rate limit, retry, production guidance |
| Binance changelog | https://developers.binance.com/en/docs/derivatives/change-log | Theo dõi breaking/deprecation changes |
| Telegram Bot API | https://core.telegram.org/bots/api | `sendMessage`, error và formatting contract |
| Telegram bot setup | https://core.telegram.org/bots/features#creating-a-new-bot | Tạo bot/token thủ công khi đến cổng production |

Không dùng blog, SDK không chính thức hoặc tài liệu Spot để suy ra contract Futures.

## 3. Binance endpoint inventory

| ID | Endpoint | Params sử dụng | Field tiêu thụ | Weight hiện hành | Cache/frequency |
|---|---|---|---|---:|---|
| B01 | `GET /fapi/v1/time` | Không | `serverTime` | 1 | Mỗi batch |
| B02 | `GET /fapi/v1/exchangeInfo` | Không | `rateLimits`, `symbols[].symbol`, `quoteAsset`, `contractType`, `status` | 1 | TTL 6 giờ |
| B03 | `GET /fapi/v1/ticker/24hr` | Không truyền `symbol` | `symbol`, `quoteVolume`, `closeTime` | 40 | Mỗi batch |
| B04 | `GET /fapi/v1/klines` | `symbol`, `interval=1m`, `limit=65`, `endTime=as_of-1` | Tuple indices 0–8 | 1/symbol | Mỗi batch, symbol qua B03 gate |
| B05 | `GET /fapi/v1/ticker/bookTicker` | Không truyền `symbol` | `symbol`, `bidPrice`, `bidQty`, `askPrice`, `askQty`, `time` | 5 | Mỗi batch |
| B06 | `GET /fapi/v1/premiumIndex` | Không truyền `symbol` | `symbol`, `markPrice`, `indexPrice`, `lastFundingRate`, `nextFundingTime`, `time` | 10 | Mỗi batch |
| B07 | `GET /futures/data/openInterestHist` | `symbol`, `period=5m`, `startTime`, `endTime`, `limit` | `symbol`, `sumOpenInterestValue`, `timestamp` | 0/symbol | Tối đa 20 symbol/batch |
| B08 | `GET /fapi/v1/fundingInfo` | Không | `symbol`, `fundingIntervalHours` | 0 | Cache 30 phút; symbol vắng mặt dùng chu kỳ chuẩn 8h |

Weight phải được xác minh lại trước mỗi release. Binance ghi rõ header `X-MBX-USED-WEIGHT-1M` của all-symbol bookTicker không chính xác; budget endpoint này phải dùng weight trong tài liệu chính thức.

## 4. Contract chi tiết

### B01 — Server time

- Success: HTTP 200, JSON object có `serverTime` integer milliseconds.
- Validation: `abs(serverTime - local_receive_time)` không vượt clock-skew policy.
- Failure: không xác định được `as_of` đáng tin cậy thì fail batch.

### B02 — Exchange information

- Chỉ giữ symbol có `quoteAsset=USDT`, `contractType=PERPETUAL`, `status=TRADING`.
- `exchangeInfo.serverTime` không dùng để đồng bộ giờ; Binance yêu cầu dùng B01.
- `rateLimits` là nguồn runtime để tính REQUEST_WEIGHT headroom.
- Schema phải cho phép field mới xuất hiện mà không làm parser vỡ, nhưng field bắt buộc thiếu thì invalid.

### B03 — 24-hour ticker

- All-symbol response là array; `quoteVolume` là numeric string.
- Gate: `Decimal(quoteVolume) >= MIN_24H_QUOTE_VOLUME`.
- Chỉ map symbol đang có trong universe B02; bỏ field không dùng.
- Endpoint lỗi hoặc response không map được universe thì fail batch.

### B04 — Kline

Mỗi candle là tuple 12 phần tử:

| Index | Nghĩa | Dùng |
|---:|---|---|
| 0 | Open time | Có |
| 1 | Open | Có |
| 2 | High | Có |
| 3 | Low | Có |
| 4 | Close | Có |
| 5 | Base asset volume | Không dùng cho Volume 5m |
| 6 | Close time | Có |
| 7 | Quote asset volume | Có |
| 8 | Number of trades | Có |
| 9 | Taker buy base volume | Không |
| 10 | Taker buy quote volume | Không |
| 11 | Ignore | Không |

Request sử dụng `interval=1m`, `limit=65`, `endTime=as_of-1ms`. Không dựa vào “most recent” nếu không truyền `endTime`, vì response có thể chứa candle thuộc window khác khi request chậm.

Validation: đúng 65 tuple; openTime cách nhau 60,000ms; mỗi tuple đúng 12 phần tử theo contract hiện hành; OHLC >0; `High >= max(Open, Close, Low)`; `Low <= min(Open, Close, High)`; quote volume ≥0; trades integer ≥0; mọi `openTime < as_of`, `closeTime <= as_of-1ms`.

### B05 — Book ticker

- All-symbol array; field bắt buộc: `symbol`, `bidPrice`, `bidQty`, `askPrice`, `askQty`, `time`.
- Numeric fields parse bằng decimal; mọi price/qty >0; `askPrice >= bidPrice`.
- Age tại thời điểm đánh giá ≤ `MARKET_SNAPSHOT_MAX_AGE_SECONDS`.
- Tính spread và top-book notional trước universe percentile/Top 20 selection để hard spread gate thực sự là gate universe.
- Đây chỉ là best bid/ask; RPI orders không hiển thị và dữ liệu không đại diện full order-book depth.

### B06 — Premium index

- All-symbol array; field dùng: `markPrice`, `indexPrice`, `lastFundingRate`, `nextFundingTime`, `time`.
- `markPrice/indexPrice >0`; funding có thể âm, bằng 0 hoặc dương.
- Age ≤ `MARKET_SNAPSHOT_MAX_AGE_SECONDS`.
- Basis tự tính từ mark và index; không dùng endpoint basis riêng.

### B07 — Open-interest statistics

- Dùng `sumOpenInterestValue`, không dùng `sumOpenInterest`.
- Query phải bao phủ hai period kết thúc tại `as_of-5m` và `as_of`; request `limit` tối thiểu 2, ưu tiên truyền `startTime/endTime` rõ ràng.
- Sort theo timestamp; reject duplicate, prior value ≤0, thiếu một kỳ hoặc khoảng cách không đúng 300,000ms.
- Binance có thể bỏ record của kỳ không có giao dịch; không nội suy hoặc coi là 0.
- `timestamp` là thời điểm kết thúc period; cho phép delay trong `OI_STALE_TOLERANCE_SECONDS` nhưng mapping logic vẫn phải gắn vào đúng period boundary.
- Endpoint có IP limit riêng 1,000 requests/5 phút; Top 20 chỉ dùng tối đa 20 calls/batch.

## 5. HTTP và lỗi Binance

| Nhóm | Xử lý |
|---|---|
| 2xx + schema hợp lệ | Accept |
| 2xx + schema sai/field bắt buộc thiếu | Contract error; không retry vô hạn |
| 400/404 | Request/schema error; không retry cùng request |
| 408/timeout/connection reset | Retry trong retry budget |
| 429 | Dừng phát request mới; tôn trọng `Retry-After`; batch có thể fail vì deadline |
| 418 | Dừng batch ngay, mở circuit/cooldown và admin alert |
| 5xx | Retry idempotent với backoff/jitter trong whole-batch deadline |

Mỗi response cần ghi operational metadata đã redacted: endpoint ID, status, latency, attempt, documented/projected weight và relevant weight headers. Không log raw payload dài hạn.

## 6. Telegram contract

Endpoint: `POST https://api.telegram.org/bot{TOKEN}/sendMessage`.

| Input | Quy tắc |
|---|---|
| `chat_id` | Secret/config bắt buộc; không log |
| `text` | 1–4096 ký tự sau entity parsing |
| `parse_mode` | Đề xuất `HTML` để escaping có quy tắc rõ |
| `link_preview_options` | Tắt preview để report gọn |
| `disable_notification` | Cấu hình được; mặc định false |

Success chỉ khi HTTP/API response `ok=true` và trả Message. Flood control dùng `parameters.retry_after`; retry không được commit state trước success. Token chỉ có ở environment/secret store và phải redaction khỏi URL/error/log.

Nếu report vượt 4096 ký tự, renderer chia tại candidate boundary. Part 1 chứa header/context; các part có `Part i/n` và cùng `as_of`. Toàn bộ send group chỉ được coi thành công khi mọi part thành công; nếu gửi một phần rồi lỗi, không commit state và admin alert phải nêu partial delivery.

## 7. Artifact cần thu thập trước implementation

Chỉ thu thập dữ liệu công khai và redacted:

- Fixture JSON success cho B01–B07; mỗi fixture ghi source URL, captured-at UTC và schema version cục bộ.
- Fixture lỗi: missing field, numeric string sai, empty array, unknown extra field, stale timestamp, duplicate record.
- Response headers mẫu để kiểm tra request weight, loại bỏ cookie/IP/identifier nếu có.
- Telegram success/error fixture tự tạo đã redacted; không lưu token/chat ID thật.
- Golden input bundle gồm ít nhất 25 symbol để kiểm thử Top 15 + Top 5; load manifest giả lập >500 symbol không cần raw market history dài hạn.

Fixture là test artifact nhỏ, cố định và đã ẩn dữ liệu nhạy cảm; không phải kho dữ liệu thị trường hay log nghiệp vụ dài hạn.

## 8. Change-control

Trước mỗi release:

1. Đọc Binance changelog và Telegram Bot API recent changes.
2. So sánh parameter/field/weight với catalog này.
3. Chạy contract fixtures và live smoke.
4. Nếu weight/schema đổi, cập nhật catalog, request budget và test trước code.
5. Không tự chuyển sang endpoint yêu cầu API key để khắc phục dữ liệu thiếu.
