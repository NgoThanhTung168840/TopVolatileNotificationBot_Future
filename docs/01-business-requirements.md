# Đặc tả nghiệp vụ TopFuturesNotificationBot

## 1. Mục tiêu, phạm vi và ranh giới

TopFuturesNotificationBot là repository độc lập dùng public market data của Binance USDⓈ-M Futures cho hai luồng nghiệp vụ độc lập:

1. `Periodic Opportunity Report`: xếp hạng tương đối bằng `Opportunity Score` và gửi tối đa ba quan sát qua Telegram sau mỗi mốc 5 phút.
2. `Short-Term Persistent Trend Alert`: theo dõi giá thời gian thực để cảnh báo riêng khi một hợp đồng hình thành xu hướng tăng hoặc giảm tương đối đều trong khoảng ngắn 5–15 phút.

Universe chỉ gồm symbol đồng thời thỏa `quoteAsset = USDT`, `contractType = PERPETUAL`, `status = TRADING`. Không gồm USDC perpetual hoặc delivery contract.

Bot không khuyến nghị LONG/SHORT, BUY/SELL; không đặt, sửa hoặc hủy lệnh; không dùng Binance API key; không truy cập account/trading endpoint; không sao chép code, cấu hình, secret hoặc Git history từ bot Spot. Score là công cụ xếp hạng tương đối, không phải xác suất thắng và không hoàn toàn so sánh tuyệt đối giữa các ngày.

Luồng báo cáo 5 phút tiếp tục là REST-first và chỉ dùng nến 1 phút đã đóng. Short-Term Persistent Trend Alert dùng Binance public WebSocket để cập nhật nến 1 phút/cửa sổ trượt và public REST để xác minh trước khi gửi. Không có database hoặc kho lịch sử nghiệp vụ dài hạn; mọi cửa sổ, cooldown và state cảnh báo chỉ ở RAM và reset sau restart.

Hai luồng không chia sẻ lịch chạy, ranking state hoặc streak. Mất WebSocket, reconnect hay lỗi Trend Alert không được dừng, trì hoãn hoặc làm thay đổi kết quả Periodic Opportunity Report.

## 2. Mô hình thời gian

Mọi phép tính dùng UTC; Telegram mặc định hiển thị `Asia/Bangkok`. Mỗi batch đại diện cho half-open interval `[window_start, window_end)` và:

- `as_of = window_end`.
- `window_start = as_of - 5 phút`.
- Candle hợp lệ phải có `openTime < as_of` và `closeTime <= as_of - 1ms`.
- Batch `10:00–10:05` chỉ dùng candle có openTime `10:00, 10:01, 10:02, 10:03, 10:04`; không lấy `10:05`.
- Trigger chạy tại `as_of + REPORT_GRACE_SECONDS`, mặc định 10 giây.
- Không bắt đầu batch mới khi batch trước chưa kết thúc; một `as_of` chỉ được gửi tối đa một report trong cùng tiến trình.

Mỗi symbol cần đúng 65 candle 1m liên tục đã đóng: 60 candle cho 12 baseline window trước và 5 candle cho current window. Không dùng current window trong baseline, không nội suy missing minute, không chấp nhận duplicate/future/open candle. Hợp đồng mới chưa đủ dữ liệu bị loại với reason code `INSUFFICIENT_CANDLE_HISTORY`.

## 3. Luồng xử lý

1. Lấy server time; xác định `as_of` và kiểm tra clock skew.
2. Lấy/cache `exchangeInfo`; tạo universe USDT PERPETUAL TRADING.
3. Lấy ticker 24h toàn thị trường; áp dụng gate volume 24h.
4. Lấy 65 candle 1m cho các symbol qua gate 24h, theo batch và concurrency giới hạn.
5. Kiểm tra candle coverage, tính candle metrics; áp dụng gate volume 5m và trade count.
6. Lấy bookTicker toàn thị trường một lần; áp dụng spread/freshness gate trước khi tính universe percentile.
7. Tính universe percentile; chọn Top 15 composite cộng Top 5 Swing để enrich, tối đa 20 symbol.
8. Lấy premiumIndex toàn thị trường một lần và OI history cho tối đa 20 symbol.
9. Kiểm tra freshness/alignment; tính component và Opportunity Score.
10. Áp dụng mọi gate bắt buộc, xếp hạng và lấy tối đa Top 3; không bù symbol dưới gate.
11. Render/gửi Telegram. Chỉ commit rank và streak sau khi gửi thành công.

## 4. Công thức cuối cùng

Ký hiệu `O/H/L/C` là OHLC; `QV` là quote asset volume; `N` là number of trades. Mọi metric current dùng đúng `[as_of-5m, as_of)` hoặc cửa sổ được nêu.

| Chỉ số | Công thức và quy tắc |
|---|---|
| Swing 1m/5m/15m | `(max High - min Low) / min Low × 100`; `min Low > 0`. Swing đo quãng giá từ đáy lên đỉnh, không biểu diễn hướng. |
| Return 5m | `(Close cuối - Open đầu) / Open đầu × 100`; Return biểu diễn hướng ròng. |
| Position 5m | `(Close cuối - Low 5m) / (High 5m - Low 5m) × 100`; hợp lệ trong `[0,100]`; `High 5m = Low 5m` thì invalid. |
| Volume 5m | Tổng `quoteAssetVolume` của 5 candle current, USDT. |
| RVOL 5m | `Volume 5m current / median(Volume 5m của 12 window hoàn chỉnh trước)`. |
| Trade Count 5m | Tổng `numberOfTrades` của 5 candle current. |
| Activity Ratio | `Trade Count 5m current / median(Trade Count 5m của 12 window trước)`. |
| Spread bps | `(askPrice - bidPrice) / ((askPrice + bidPrice)/2) × 10,000`; 5 bps = 0,05%. |
| Bid Notional | `bidPrice × bidQty`. |
| Ask Notional | `askPrice × askQty`. |
| Top-book Notional | `min(Bid Notional, Ask Notional)`; snapshot tức thời, không phải full depth. |
| OI Change 5m | `(sumOpenInterestValue(as_of) - sumOpenInterestValue(as_of-5m)) / sumOpenInterestValue(as_of-5m) × 100`. |
| Funding Rate | `lastFundingRate × 100`, lấy từ premiumIndex. |
| Basis | `(markPrice - indexPrice) / indexPrice × 100`. |
| Last Price | Close của candle 1m cuối đã đóng trước `as_of`. |
| Mark Price | `markPrice` snapshot từ premiumIndex, kèm source timestamp/age. |

Swing invalid nếu `min Low <= 0`. Baseline median phải lớn hơn 0. Missing/invalid không bao giờ được đổi thành 0.

## 5. Hard liquidity và data-quality gates

Các gate mặc định, cấu hình được bằng environment:

| Gate | Mặc định | Ý nghĩa |
|---|---:|---|
| `MIN_24H_QUOTE_VOLUME` | 20,000,000 USDT | `quoteVolume` từ ticker 24h. |
| `MIN_5M_QUOTE_VOLUME` | 100,000 USDT | Volume current 5m. |
| `MIN_5M_TRADE_COUNT` | 200 | Trade Count current 5m. |
| `MAX_SPREAD_BPS` | 5 | Spread tối đa; 5 bps = 0,05%. |
| `MIN_CANDLE_COVERAGE` | 1.0 | Bắt buộc đủ 65/65 candle liên tục. |
| `MIN_TOP_BOOK_NOTIONAL` | 0 USDT | Gate tùy chọn; 0 là tắt trong baseline đầu. |
| `MIN_OPPORTUNITY_SCORE` | 60 | Ngưỡng dry-run ban đầu, không thay thế liquidity gates. |

Symbol trượt bất kỳ volume, trade count, spread hoặc data-quality gate nào không được vào Top 3 dù score cao. Các ngưỡng là baseline cho dry-run/pilot, không phải tối ưu vĩnh viễn.

## 6. Percentile và sàng lọc Top 20

`universe đủ điều kiện` là các symbol đúng scope, đủ candle hợp lệ và qua hard liquidity gates có thể đánh giá trước enrichment: volume 24h, volume 5m, trade count 5m và candle coverage. Spread gate được áp dụng ngay sau all-symbol bookTicker; symbol trượt gate bị loại khỏi enrichment scoring/final ranking.

Với metric hợp lệ:

`pctl = 100 × (average_rank - 1) / (N - 1)`

- Rank tăng dần: metric cao hơn có percentile cao hơn; ties dùng average rank.
- `N = 1` thì percentile = 50; output luôn trong `[0,100]`.
- Inverse spread dùng metric `-Spread bps`.
- Missing/invalid bị loại theo gate, không nhận percentile 0.
- Swing, RVOL và Activity percentile được tính trên toàn universe đủ điều kiện và giữ nguyên sau khi vào Top 20.

Preliminary Score:

`50% × Universe Pctl(Swing 5m) + 30% × Universe Pctl(RVOL) + 20% × Universe Pctl(Activity Ratio)`

Chọn candidate enrichment theo hai nhánh:

1. Top 15 theo Preliminary Score.
2. Thêm Top 5 theo Swing 5m chưa có trong Top 15.
3. Hợp nhất, loại trùng, tối đa `PRELIMINARY_TOP_N = 20`.

Tie-break deterministic cho selection/ranking phụ: Swing 5m giảm dần, Volume 5m giảm dần, symbol alphabet tăng dần. `Swing Rank` là rank Swing 5m trên toàn universe đủ điều kiện, dùng cùng tie policy và được đưa vào Telegram.

## 7. Opportunity Score

- `Volatility = 20% × Universe Pctl(Swing 1m) + 50% × Universe Pctl(Swing 5m) + 30% × Universe Pctl(Swing 15m)`.
- `Relative Volume = Universe Pctl(RVOL)`.
- `Trade Activity = Universe Pctl(Activity Ratio)`.
- `OI Activity = Enriched Pctl(abs(OI Change 5m))`.
- `Execution Quality = 70% × Enriched Pctl(-Spread bps) + 30% × Enriched Pctl(log10(1 + Top-book Notional))`.
- `Opportunity Score = 40% × Volatility + 20% × Relative Volume + 15% × Trade Activity + 15% × OI Activity + 10% × Execution Quality`.

`Enriched Pctl` tính trong nhóm Top 20 còn đủ enrichment và qua spread/freshness gates. Final tie-break: Opportunity Score, Volatility, Relative Volume, OI Activity, Volume 5m giảm dần, rồi symbol tăng dần. Tính bằng precision đầy đủ; chỉ làm tròn 1 chữ số khi hiển thị.

Score 60 không có nghĩa xác suất thắng 60%; score không phải gate duy nhất và không thay thế liquidity/data-quality gates.

## 8. OI, snapshot và freshness

OI lấy từ `GET /futures/data/openInterestHist?period=5m`, field `sumOpenInterestValue`. Phải map đúng hai timestamp kỳ liên tiếp: `as_of-5m` và `as_of`, cho phép độ trễ tối đa `OI_STALE_TOLERANCE_SECONDS = 90`. Không dùng hai record “gần nhất” mà không kiểm tra timestamp. Record có thể trả sai thứ tự nên phải sort, reject duplicate, missing endpoint, prior value `<= 0` hoặc lệch kỳ.

OI là component bắt buộc: candidate thiếu/stale OI bị loại với reason code, không hiển thị OI `0%` hoặc `N/A` trong normal candidate. `abs(OI Change)` dùng chấm điểm nhưng Telegram giữ dấu.

BookTicker và premiumIndex phải có giá/quantity/timestamp hợp lệ, age không quá `MARKET_SNAPSHOT_MAX_AGE_SECONDS = 15`. Bid/ask price và qty phải > 0; `askPrice >= bidPrice`; `markPrice/indexPrice > 0`. Snapshot stale làm candidate bị loại. `MIN_TOP_BOOK_NOTIONAL` có thể bật làm gate sau pilot; spread luôn là gate độc lập.

## 9. Market Context

Context không chỉ có BTC/ETH mà còn mô tả breadth của universe đủ dữ liệu:

- BTCUSDT và ETHUSDT: Return 5m, Swing 5m, RVOL; lỗi riêng hiển thị `N/A` và không hỏng report.
- Số symbol Return 5m > 0 / < 0; Return = 0 không nằm trong hai số và được ghi riêng nếu khác 0.
- Median Swing 5m của universe hợp lệ.
- Số symbol có RVOL > 2x.

Nhãn Tăng/Giảm/Đi ngang chỉ mô tả dữ liệu. Nếu cần mô tả quan hệ giá/OI, chỉ dùng `PRICE_UP_OI_UP`, `PRICE_DOWN_OI_UP`, `PRICE_UP_OI_DOWN`, `PRICE_DOWN_OI_DOWN`, `NEUTRAL`, kèm disclaimer không phải khuyến nghị.

## 10. State và streak

State so với report Telegram gửi thành công gần nhất trong cùng process:

- `NEW`: không nằm trong Top 3 thành công trước; streak 1.
- `UP`: rank number giảm; `DOWN`: rank number tăng; `HOLD`: rank không đổi.
- Streak là số report thành công liên tiếp symbol xuất hiện trong Top 3, tăng bất kể trạng thái thay đổi.
- Ví dụ: `#3 NEW ×1 → #2 UP ×2 → #1 UP ×3 → #1 HOLD ×4`.
- Rời Top 3 thì xóa state; quay lại là `NEW ×1`.
- Restart làm toàn bộ candidate đầu tiên thành `NEW ×1`.
- Telegram fail không advance rank/streak; commit chỉ sau send thành công.

## 11. Telegram output

Mỗi normal report có `as_of`, trạng thái batch, universe counts, disclaimer, market context và tối đa `TOP_N = 3` candidate. Mỗi candidate bắt buộc có:

- Opportunity Rank/Score, Swing Rank, NEW/UP/DOWN/HOLD và streak.
- Swing 1m/5m/15m, Return 5m, `Position 5m`.
- Volume 5m, RVOL, Trade Count, Activity Ratio.
- Spread bps, Top-book Notional.
- OI Change 5m, Funding Rate, Basis.
- Last Price, Mark Price; timestamp/age khi cần.
- Link `https://www.binance.com/en/futures/{SYMBOL}`.

```text
USDⓈ-M Futures Opportunities | as_of 10:05 ICT
Quan sát dữ liệu, không phải khuyến nghị giao dịch.
BTC 5m: -0.42% | ETH: -0.61%
Tăng/Giảm/Đi ngang: 121/396/3 | Median Swing: 0.38% | RVOL > 2x: 47

#1 WIFUSDT · Score 92.4 · Swing Rank #3 · NEW ×1
Swing 1m/5m/15m: 0.8% / 2.4% / 3.1% | Return 5m: +1.2%
Position 5m: 82% | Vol 5m: 4.2M USDT | RVOL: 2.7x
Trades: 8,420 | Activity: 2.1x | Spread: 1.4 bps | Top book: 84K USDT
OI 5m: +3.6% | Funding: +0.0100% | Basis: +0.035%
Last: 1.2345 | Mark: 1.2342 | Data age: 4s
https://www.binance.com/en/futures/WIFUSDT
```

Không dùng “LONG NOW”, “SHORT NOW”, “BUY”, “SELL” hoặc icon mang hàm ý đặt lệnh. Renderer phải HTML-escape dữ liệu và tuân thủ giới hạn message. Không ép đủ ba candidate.

Nếu batch thành công nhưng không có candidate, vẫn gửi heartbeat ghi rõ “Batch thành công; không có ứng viên đủ tiêu chuẩn”. Batch lỗi kỹ thuật không được giả dạng heartbeat/normal report.

## 12. Endpoint và chiến lược REST

Base URL `https://fapi.binance.com`; chỉ public market-data endpoint:

| Thứ tự | Endpoint | Cách gọi | Mục đích | Weight hiện hành* |
|---:|---|---|---|---:|
| 1 | `GET /fapi/v1/time` | Một lần/batch | Server time/clock skew | 1 |
| 2 | `GET /fapi/v1/exchangeInfo` | Cache TTL 6 giờ | Universe/rate limits | 1 |
| 3 | `GET /fapi/v1/ticker/24hr` | Không truyền symbol | `quoteVolume` 24h | 40 |
| 4 | `GET /fapi/v1/klines` | Mỗi symbol qua gate 24h, `interval=1m&limit=65` | Candle metrics | 1/symbol |
| 5 | `GET /fapi/v1/ticker/bookTicker` | Không truyền symbol | Bid/ask/qty toàn thị trường | 5 |
| 6 | `GET /fapi/v1/premiumIndex` | Không truyền symbol | Mark/index/funding toàn thị trường | 10 |
| 7 | `GET /futures/data/openInterestHist` | Tối đa 20 symbol, `period=5m` | Hai kỳ OI | 0/symbol |

\* Weight xác minh từ tài liệu USDⓈ-M chính thức ngày 2026-12-03. Phải kiểm tra lại tài liệu và runtime headers khi triển khai; riêng Binance ghi header weight của all-symbol bookTicker không chính xác nên dùng weight tài liệu cho budget.

Không gọi bookTicker/premiumIndex riêng 20 lần. Cấu hình HTTP ban đầu: concurrency 8, kline batch size 25, per-request timeout 5 giây, whole-batch timeout 50 giây, retry tối đa 2 lần ngoài lần đầu, backoff 0.5s rồi 1.0s cộng jitter 0–250ms. Chỉ retry lỗi tạm thời/idempotent; tôn trọng `Retry-After`. `429` dừng phát request mới và backoff; `418` ngừng batch, không retry dồn dập và phát admin alert có cooldown.

### Request budget dự kiến

Gọi `U` là số symbol qua gate volume 24h. Base budget không retry:

- exchangeInfo còn cache: `56 + U` weight.
- exchangeInfo refresh: `57 + U` weight.
- Với `U=500`: 556/557 weight.
- Worst-case thiết kế `U=600`: 656/657 weight.
- Cận trên lý thuyết nếu toàn bộ request đều dùng đủ 3 attempts với `U=600`: 1,971 weight; implementation phải dùng retry budget chung, không mặc định retry cả batch.

Budget runtime phải chừa ít nhất 25% so với REQUEST_WEIGHT limit đọc từ exchangeInfo/header và ngừng/giảm concurrency khi projected weight vượt budget. SLO ban đầu: ≥99% batch hoàn tất trong 60 giây sau scheduled trigger.

## 13. Partial failure policy

| Tình huống | Hành vi bắt buộc |
|---|---|
| exchangeInfo lỗi/expired cache | Fail batch; không gửi ranking. |
| ticker 24h lỗi | Fail batch; không gửi ranking. |
| Kline success <90% symbol sau gate 24h | Fail batch; không gửi normal ranking. |
| Một symbol kline lỗi | Loại symbol; tiếp tục nếu coverage toàn batch ≥90%. |
| BTC/ETH context lỗi | Context `N/A`; report vẫn chạy. |
| Candidate enrichment/OI/mark/funding/book stale | Loại candidate, không thay bằng 0. |
| Không candidate sau gates | Gửi success heartbeat. |
| Telegram lỗi | Retry theo policy; không commit state. |
| Lỗi kỹ thuật batch | Không gửi normal report; gửi admin alert có cooldown nếu kênh admin khả dụng. |

## 14. Log và lưu trữ

Cho phép console và operational log ngắn hạn: error, retry, latency, request weight, health counters. Nếu bật file log: `LOG_MAX_FILE_MB=10`, `LOG_BACKUP_COUNT=3`, `LOG_RETENTION_DAYS=3`, secret redaction bắt buộc và `FILE_LOG_ENABLED=false` mặc định.

Không lưu dài hạn candle history, raw Binance payload, candidate/report/ranking history hoặc account/trading data. Không log Telegram token, chat ID hay URL chứa token. Cache universe và state chỉ trong RAM.

## 15. Tiêu chí chấp nhận tổng thể

- Mọi symbol đúng scope và qua hard gates; đúng 65 candle half-open, không candle mở/tương lai/missing/duplicate.
- Swing chia cho `min Low`; Position ghi rõ 5m; percentile candle tính trên universe, không Top 20.
- Top 20 đúng Top 15 composite + Top 5 Swing; enrichment tối đa 20; output 0–3.
- OI dùng `sumOpenInterestValue` và đúng hai timestamp kỳ liên tiếp.
- State commit-on-success; streak đếm consecutive Top-3 appearances.
- Telegram có Swing Rank, link Futures, market breadth và không có lời khuyên lệnh.
- Request budget, partial failure, secret redaction và retention đúng policy.
- Không có Binance API key, order endpoint, database hoặc dependency từ bot Spot.

## 16. Short-Term Persistent Trend Alert

> **Quy tắc hiện hành:** Đặc tả nghiệp vụ chi tiết nằm tại [14-short-term-trend-business-requirements.md](14-short-term-trend-business-requirements.md) và thay thế toàn bộ cơ chế Rapid Move legacy bên dưới. Không còn `IMPULSE`, rolling-return 60 giây, `EXTREME ±15%`, `CRITICAL ±20%` hay nâng cấp EXTREME→CRITICAL. Nội dung legacy được giữ tạm thời chỉ để truy vết migration và không được dùng làm yêu cầu triển khai mới.

### 16.0. Quyết định thay thế

- Báo cáo Top 3 vẫn REST-first, chạy sau mỗi mốc 5 phút và giữ nguyên score/ranking/state/output.
- Luồng riêng chỉ phát hiện xu hướng tăng/giảm tương đối đều trong khoảng ngắn bằng nến 1m và cửa sổ trượt 5m/10m/15m.
- WebSocket phục vụ cập nhật/phát hiện sớm; REST xác minh candidate trước Telegram.
- Không bắt buộc mọi nến cùng màu; quyết định dựa trên slope, regression fit, directional efficiency, progressive closes, cấu trúc giá, return chuẩn hóa volatility, volume/activity và execution quality.
- 15m là bằng chứng hỗ trợ, không phải hard gate gây trễ.
- Không viết hoặc sửa code theo cơ chế mới trước khi technical design, API/fixture plan và migration plan được duyệt.

## 16-L. Rapid Move legacy — KHÔNG CÒN HIỆU LỰC

### 16.1. Mục tiêu và ranh giới

Rapid Move Alert là luồng bổ sung độc lập, dùng để phát hiện và thông báo sớm một symbol tăng hoặc giảm mạnh trong thời gian ngắn. Luồng này:

- Không thay thế, trì hoãn hoặc thay đổi báo cáo Top 3 mỗi 5 phút.
- Không tham gia Opportunity Score, Top 20, Top 3 hoặc NEW/UP/DOWN/HOLD của báo cáo định kỳ.
- Không dự đoán giá tương lai và không gắn nhãn LONG/SHORT, BUY/SELL.
- Chỉ mô tả chuyển động đã quan sát: `TĂNG MẠNH` hoặc `GIẢM MẠNH`.
- Không đặt lệnh, không dùng Binance API key và không truy cập account/trading endpoint.

### 16.2. Nguồn dữ liệu và rolling window

- Discovery universe vẫn lấy từ `exchangeInfo`: `quoteAsset=USDT`, `contractType=PERPETUAL`, `status=TRADING`.
- Phát hiện sơ bộ dùng public Binance USDⓈ-M WebSocket all-market mini ticker stream `!miniTicker@arr` tại routed market URL `wss://fstream.binance.com/market/ws/!miniTicker@arr`, update khoảng 1 giây. Contract detection dùng `E` làm event time, `s` làm symbol và `c` làm Current/Last Price. Chỉ xử lý symbol thuộc universe đã xác minh; field khác không được dùng thay thế ngầm. Không dùng legacy URL thiếu `/market` vì Binance đã tách Public/Market/Private route.
- Bot giữ một ring buffer trong RAM cho từng symbol, tối thiểu đủ giá và event time của 60 giây gần nhất.
- Cửa sổ là rolling 60 giây theo event time, không phụ thuộc ranh giới nến. Một chuyển động bắt đầu lúc `10:00:37` có thể được phát hiện trước `10:01:37`, không chờ nến 1m đóng.
- Giá tham chiếu là observation hợp lệ mới nhất có event time `<= current_event_time - 60s`. Không dùng observation mới hơn mốc này để làm nhỏ biến động.
- Observation quá cũ, đảo event time, duplicate, future hoặc giá `<=0` bị loại. Sau reconnect phải warm-up đủ 60 giây trước khi được phát cảnh báo.

`Rapid Return 60s = (Current Price - Reference Price 60s) / Reference Price 60s × 100`

Rapid Return giữ dấu: số dương là tăng; số âm là giảm. Logic threshold phải đối xứng tuyệt đối giữa hai chiều.

### 16.3. Mức cảnh báo mặc định

| Mức | Điều kiện rolling 60s | Hành vi |
|---|---:|---|
| `EXTREME` | `abs(Rapid Return 60s) >= 15%` và `< 20%` | Gửi cảnh báo lần đầu nếu qua mọi verification gate. |
| `CRITICAL` | `abs(Rapid Return 60s) >= 20%` | Gửi lần đầu hoặc nâng cấp từ EXTREME. |

Biên threshold là inclusive: `+15.000%`, `-15.000%`, `+20.000%`, `-20.000%` đều đạt mức tương ứng. Không có cảnh báo mức thấp hơn 15% trong baseline đầu.

Các ngưỡng cấu hình:

| Cấu hình | Mặc định |
|---|---:|
| `RAPID_MOVE_WINDOW_SECONDS` | 60 |
| `RAPID_MOVE_EXTREME_PERCENT` | 15 |
| `RAPID_MOVE_CRITICAL_PERCENT` | 20 |
| `RAPID_MOVE_CONFIRMATION_UPDATES` | 3 |
| `RAPID_MOVE_COOLDOWN_SECONDS` | 300 |
| `RAPID_MOVE_RESET_PERCENT` | 7 |
| `RAPID_MOVE_WS_STALE_SECONDS` | 10 |
| `RAPID_MOVE_MAX_LAST_MARK_DEVIATION_PERCENT` | 2 |
| `RAPID_MOVE_MIN_TOP_BOOK_NOTIONAL` | 10,000 USDT |
| `RAPID_MOVE_VERIFICATION_CONCURRENCY` | 4 |
| `RAPID_MOVE_PENDING_QUEUE_CAPACITY` | 100 |
| `RAPID_MOVE_TELEGRAM_MAX_ALERTS_PER_MINUTE` | 6 |

Thay đổi threshold production phải cập nhật tài liệu, fixture/golden test và được duyệt; không tự điều chỉnh dựa trên lịch sử.

### 16.4. Confirmation và REST verification gates

Chạm threshold WebSocket mới chỉ tạo `pending event`. Chỉ gửi Telegram khi:

1. Có tối thiểu `RAPID_MOVE_CONFIRMATION_UPDATES` observation hợp lệ liên tiếp vẫn cùng chiều và vẫn đạt threshold; không chấp nhận spike một tick.
2. Symbol vẫn thuộc universe hợp lệ tại thời điểm xác minh.
3. Public REST `bookTicker` xác nhận bid/ask hợp lệ, spread `<= MAX_SPREAD_BPS` và snapshot không stale.
4. Public REST `premiumIndex` xác nhận Mark Price hợp lệ, không stale và `abs(Last-Mark)/Mark × 100 <= RAPID_MOVE_MAX_LAST_MARK_DEVIATION_PERCENT`.
5. `Top-book Notional >= RAPID_MOVE_MIN_TOP_BOOK_NOTIONAL` để loại chuyển động trên sổ lệnh quá mỏng.
6. Alert đầu tiên chỉ dùng dữ liệu nhanh bắt buộc. Volume 1m, RVOL, Trade Activity, OI và Funding không phải verification gate và không xuất hiện trong baseline alert đầu tiên; tránh tăng latency hoặc biến dữ liệu chậm thành dữ liệu “tức thời”.
7. Toàn bộ verification hoàn tất trong deadline ngắn của alert. Timeout, 429/418, schema mismatch hoặc dữ liệu mâu thuẫn phải fail-closed: không gửi rapid alert.

REST verification chỉ chạy cho pending event, không polling toàn bộ universe mỗi tick. Phải có concurrency, request-weight budget và cooldown riêng để alert storm không làm cạn budget của báo cáo 5 phút; Periodic Opportunity Report được ưu tiên tài nguyên.

Pending verification queue có tối đa 100 event và tối đa 4 verification chạy đồng thời. Event mới cùng `(symbol, direction, level)` được coalesce với event đang chờ. Khi đầy queue, ưu tiên CRITICAL, sau đó event có `abs(Rapid Return)` lớn hơn; event bị drop phải tăng operational counter. Telegram Rapid Move tối đa 6 alert/phút toàn bot; CRITICAL được ưu tiên nhưng không vượt hard cap.

### 16.5. State machine và chống spam

State Rapid Move được quản lý riêng theo `(symbol, direction)`:

- `IDLE`: chưa có sự kiện hoạt động.
- `PENDING_EXTREME` hoặc `PENDING_CRITICAL`: WebSocket đã chạm threshold, đang confirmation/REST verification.
- `ALERTED_EXTREME`: đã gửi cảnh báo mức 15%.
- `ALERTED_CRITICAL`: đã gửi mức 20%.
- `COOLDOWN`: không gửi lại cùng symbol và cùng chiều trong 5 phút.

Quy tắc:

- `15% → 16% → 17%` chỉ gửi một EXTREME alert.
- Trong cooldown, `EXTREME → CRITICAL` được phép gửi đúng một alert nâng cấp.
- Cùng level, cùng symbol, cùng chiều không gửi lại trong cooldown.
- Chiều ngược lại được quản lý độc lập nhưng vẫn phải qua confirmation và verification đầy đủ.
- State chỉ reset/re-arm sau khi `abs(Rapid Return 60s) < RAPID_MOVE_RESET_PERCENT` hoặc cooldown kết thúc và điều kiện reset đã thỏa.
- Telegram send fail không chuyển state thành ALERTED; retry tuân thủ Telegram policy và không làm ảnh hưởng state của báo cáo định kỳ.
- Restart/reconnect xóa rolling state; phải warm-up lại, không backfill và không phát alert từ khoảng trống dữ liệu.

### 16.6. Telegram output

Mỗi Rapid Move Alert là một thông báo riêng, không gộp vào Top 3 report và không bắt buộc chờ mốc 5 phút. Nội dung tối thiểu:

- Loại thông báo `BIẾN ĐỘNG GIÁ ĐỘT NGỘT`.
- Symbol và mô tả `TĂNG MẠNH` hoặc `GIẢM MẠNH`.
- Level `EXTREME` hoặc `CRITICAL`.
- Rapid Return 60s và, nếu đủ dữ liệu, Return 30s.
- Last Price, Mark Price, spread và data age.
- Event time theo UTC và `Asia/Bangkok`.
- Link Binance Futures đã validate.
- Disclaimer: “Cảnh báo biến động đã quan sát, không phải khuyến nghị giao dịch.”

Ví dụ:

```text
BIẾN ĐỘNG GIÁ ĐỘT NGỘT | EXTREME
SOLUSDT — TĂNG MẠNH
Thay đổi rolling 60s: +17.82% | 30s: +11.46%
Last: 184.25 | Mark: 183.91 | Spread: 1.2 bps
Phát hiện: 10:01:18 ICT | Data age: 1s
https://www.binance.com/en/futures/SOLUSDT
Cảnh báo biến động đã quan sát, không phải khuyến nghị giao dịch.
```

Renderer áp dụng cùng HTML escaping, secret redaction và giới hạn Telegram như report định kỳ. Không dùng wording dự đoán, xác suất thắng hoặc hàm ý đặt lệnh.

### 16.7. Resilience và cô lập lỗi

- WebSocket disconnect phải reconnect với bounded exponential backoff và jitter.
- Sau reconnect phải resubscribe/khôi phục stream, xóa buffer không liên tục và warm-up 60 giây.
- Heartbeat/ping-pong và stale-event watchdog phát hiện kết nối treo.
- Một symbol malformed chỉ quarantine symbol đó; lỗi diện rộng làm Rapid Move Alert degraded nhưng không dừng report 5 phút.
- Alert storm phải có global concurrency/rate limit và bounded pending queue. Khi quá tải, drop/coalesce event theo symbol/level có metric rõ ràng; không tạo unbounded task/memory.
- Không lưu dài hạn tick, rolling buffer, rapid-event history hoặc alert history. Operational counters không chứa raw price history hay secret.

### 16.8. Tiêu chí chấp nhận Rapid Move Alert

- Boundary đúng cho `14.999%/15.000%/15.001%` và `19.999%/20.000%/20.001%`, ở cả chiều tăng và giảm.
- Rolling 60 giây dùng event time đúng, không phụ thuộc candle boundary; xử lý duplicate/out-of-order/stale/future events.
- Spike một tick, invalid price, spread rộng, Last/Mark deviation lớn hoặc REST stale không tạo alert.
- Confirmation đủ ba update mới gửi; cùng level không duplicate; EXTREME được nâng cấp CRITICAL đúng một lần.
- Cooldown/reset/re-arm, opposite direction, Telegram failure, restart và reconnect có kết quả deterministic.
- Reconnect không tạo alert giả và luôn warm-up đủ cửa sổ.
- Alert storm giữ bounded tasks/memory/request weight; báo cáo Top 3 vẫn chạy đúng lịch và được ưu tiên.
- Nội dung cảnh báo tăng/giảm đối xứng, có dấu, timestamp, verification fields và disclaimer; không có LONG/SHORT/BUY/SELL.
- Test chứng minh lỗi Rapid Move pipeline không thay đổi Opportunity Score, Top 3 state/streak hoặc periodic report delivery.

## 17-L. Quyết định Rapid Move legacy — KHÔNG CÒN HIỆU LỰC

Chủ dự án duyệt ngày 2026-12-04 (Asia/Bangkok):

1. Detection dùng `wss://fstream.binance.com/market/ws/!miniTicker@arr`; `E` là event time, `s` là symbol, `c` là Last Price.
2. Last–Mark deviation tối đa 2%.
3. Minimum Top-book Notional là 10,000 USDT.
4. Verification concurrency 4, pending queue 100, Telegram cap 6 rapid alert/phút.
5. Alert đầu tiên chỉ có Rapid Return, Last, Mark, Spread, Top-book Notional, timestamp/data age và link; không chờ OI/Volume/RVOL/Trade Activity/Funding.

## 18. Tham chiếu chính thức

- [Binance USDⓈ-M Futures REST market data](https://developers.binance.com/en/docs/catalog/core-trading-derivatives-trading-usd-s-m-futures/api/rest-api/market-data)
- [Binance USDⓈ-M Futures WebSocket market streams](https://developers.binance.com/en/docs/products/derivatives-trading-usds-futures/websocket-market-streams/Connect)
- [Binance live subscribe/unsubscribe](https://developers.binance.com/en/docs/products/derivatives-trading-usds-futures/websocket-market-streams/Live-Subscribing-Unsubscribing-to-streams)
- [Binance WebSocket base URL split/migration](https://developers.binance.com/en/docs/products/derivatives-trading-usds-futures/websocket-market-streams/Important-WebSocket-Change-Notice)
- [Binance rate limits và reliability](https://developers.binance.com/en/docs/introduction)
