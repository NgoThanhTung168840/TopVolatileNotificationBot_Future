# T0 — Data contract và feature specification

Trạng thái: **T0-CONTRACT VÀ T0-EVIDENCE ĐÃ HOÀN TẤT — GO CHO T1**  
Ngày xác minh: 2026-12-04, Asia/Bangkok

Chủ dự án duyệt ngày 2026-12-04: confirmation chỉ dùng nến 1m đã đóng; warm-up 75 nến; cửa sổ 5m/10m/15m; toàn bộ công thức tại mục 4; và cấm hard-code production threshold trong T1.

## 1. Nguồn sự thật và coverage gap

Nguồn chính thức:

- Binance USDⓈ-M Futures REST market data: `https://developers.binance.com/en/docs/catalog/core-trading-derivatives-trading-usd-s-m-futures/api/rest-api/market-data`.
- Binance USDⓈ-M Futures market streams: `https://developers.binance.com/en/docs/catalog/core-trading-derivatives-trading-usd-s-m-futures/api/ws-streams`.
- Binance live subscribe/unsubscribe: `https://developers.binance.com/en/docs/products/derivatives-trading-usds-futures/websocket-market-streams/Live-Subscribing-Unsubscribing-to-streams`.

Orbit discovery ngày 2026-12-04 trả về resource Spot, gồm IDs:

- `urn:orbit:endpoint:v1:aNKmVAhwMBMXS8EphysfQgf7YQ9Fenkw:binance:kline-candlestick-data`;
- `urn:orbit:endpoint:v1:aNKmVAhwMBUY48FMPQQeelessWyba1JJ:binance:symbol-order-book-ticker`;
- `urn:orbit:endpoint:v1:aNKmVAhwMBMj6HHm3O5aK7FFQ12atBtj:binance:exchange-information`.

Orbit integration kết luận `Not at all` vì đây là `/api/v3` Spot và thiếu USD-M/Mark Price. Không resource Orbit nào được tái sử dụng; không suy contract Futures từ Spot.

## 2. Quyết định thời gian và tính causal

- `evaluation_time` là thời điểm đóng của một nến 1m cộng grace vận hành; mọi feature chỉ dùng nến có `close_time <= evaluation_time`.
- Confirmation production chỉ dùng nến 1m đã đóng. Update của nến đang mở chỉ phục vụ health/preview nội bộ và không được chuyển state sang `CONFIRMED`.
- Cửa sổ `W5`, `W10`, `W15` lần lượt là 5, 10, 15 nến liên tục đã đóng và cùng kết thúc tại `evaluation_time`.
- Quyết định được tính một lần cho mỗi `(symbol, final_open_time)`. Duplicate close event phải idempotent.
- Thiếu một minute, duplicate open time, open candle, future candle hoặc OHLC invalid làm toàn evaluation `INSUFFICIENT`, không nội suy.
- Warm-up tối thiểu 75 nến liên tục: 15 nến evaluation và 60 nến baseline đứng trước W15.
- Replay đi tuần tự theo event time. Label có thể dùng hindsight để chấm ground truth, nhưng detector tại `t` tuyệt đối không được đọc row/candle sau `t`.

## 3. Candle contract

Domain `TrendCandle`:

| Field | Type | Validation |
|---|---|---|
| `symbol` | uppercase string | thuộc universe đã xác minh |
| `open_time_ms` | int UTC | chia hết 60,000; tăng đúng 60,000 |
| `close_time_ms` | int UTC | `open_time+59,999` |
| `open/high/low/close` | Decimal | >0; `high>=max(open,close)`; `low<=min(open,close)` |
| `quote_volume` | Decimal | >=0; dùng REST kline index 7 / WS `q` |
| `trade_count` | int | >=0; dùng REST kline index 8 / WS `n` |
| `is_closed` | bool | phải true để confirmation |
| `source_event_time_ms` | int UTC | không future ngoài clock-skew policy |

REST `/fapi/v1/klines` là contract xác minh authoritative. WebSocket kline close event phải reconcile cùng symbol/open time/OHLCV/trade count trong tolerance số học bằng tick/step precision; mismatch fail-closed và tăng counter, không chọn giá trị thuận lợi hơn.

### 3.1. WebSocket kline acquisition

- Stream logical name: `<lowercase-symbol>@kline_1m` trên USDⓈ-M public market-stream route.
- Chỉ dùng event `e=kline`, outer `E` và object `k` có `t,T,s,i,o,c,h,l,q,n,x`; `i` phải là `1m`.
- `x=false` chỉ cập nhật preview/health. `x=true` mới tạo closed-candle candidate; duplicate `x=true` cùng `(symbol,t)` phải idempotent.
- Universe subscription được reconcile khi `exchangeInfo` đổi; unknown/non-USDT/non-PERPETUAL/non-TRADING event bị bỏ.
- Connection rotation/reconnect làm evaluation unavailable cho tới khi REST warm-up tái lập 75 nến liên tục.
- Không dùng miniTicker 24h fields để dựng OHLCV giả. Lifecycle WebSocket legacy có thể tái sử dụng, nhưng parser/domain candle phải là implementation mới.

## 4. Raw feature definitions

Với cửa sổ `Wn`, `n ∈ {5,10,15}`, đặt `C_i`, `H_i`, `L_i`, `Q_i`, `N_i`; `y_i=ln(C_i)` và `x_i=i`, từ 0 đến `n-1`.

### 4.1. Direction và return

- `net_log_return_n = y_(n-1) - y_0`.
- Direction UP khi giá trị dương; DOWN khi âm; bằng 0 là neutral.
- Mọi feature magnitude dùng `abs(net_log_return_n)`; direction chỉ đổi dấu/ánh xạ đối xứng.

### 4.2. OLS slope và fit

- `beta_n = sum((x_i-x_bar)*(y_i-y_bar)) / sum((x_i-x_bar)^2)`.
- `fitted_i = alpha + beta_n*x_i`.
- `R2_n = 1 - SSE/SST`; nếu `SST=0` thì `R2=0`, không NaN.
- `projected_move_n = exp(abs(beta_n)*(n-1))-1`, triển khai bằng `expm1(abs(beta_n)*(n-1))` để magnitude đối xứng tuyệt đối khi đảo dấu log-return.

### 4.3. Robust volatility baseline

- Dùng 59 close-to-close log returns tạo từ đúng 60 baseline candles ngay trước W15; không gồm bất kỳ candle evaluation nào. Quy tắc này giữ warm-up đã duyệt là 75 candles (`60 baseline + 15 evaluation`).
- `sigma_1m = 1.4826 * median(abs(r_j - median(r)))`.
- Với từng `Wn`, floor riêng bằng `max(raw_sigma_1m, tick_size/C_0(Wn))`; không dùng chung `C_0` của W15 cho W5/W10. `tick_size` lấy từ `PRICE_FILTER.tickSize` của exchangeInfo snapshot cùng universe version.
- `slope_strength_n = projected_move_n / (sigma_1m*sqrt(n-1))`.
- `return_vol_strength_n = abs(net_log_return_n) / (sigma_1m*sqrt(n-1))`.

### 4.4. Directional efficiency

- `path_n = sum(abs(C_i-C_(i-1)))`, `i=1..n-1`.
- `efficiency_n = abs(C_(n-1)-C_0)/path_n`.
- Nếu `path_n=0`, efficiency bằng 0.

### 4.5. Progressive close ratio

- UP: tỷ lệ `C_i>C_(i-1)`.
- DOWN: tỷ lệ `C_i<C_(i-1)`.
- Tie không tính là bước thuận hướng nhưng vẫn nằm trong denominator `n-1`.

### 4.6. Market structure

- UP high-progress ratio: tỷ lệ `H_i>H_(i-1)`; low-progress ratio: `L_i>=L_(i-1)`.
- DOWN high-progress ratio: `H_i<=H_(i-1)`; low-progress ratio: `L_i<L_(i-1)`.
- `structure_n = 0.5*high_progress + 0.5*low_progress`.
- Dấu bằng chỉ được chấp nhận ở phía bảo toàn cấu trúc, không ở phía tạo cực trị mới.

### 4.7. Pullback và single-candle contribution

- Directional step UP là `C_i-C_(i-1)`; DOWN là `C_(i-1)-C_i`.
- `single_candle_contribution_n = max(max(directional_step,0))/abs(C_(n-1)-C_0)`; net move 0 trả `+Infinity` và veto.
- UP pullback là maximum drawdown từ running close high; DOWN là maximum rebound từ running close low.
- `pullback_ratio_n = max_adverse_excursion / abs(C_(n-1)-C_0)`; net move 0 trả `+Infinity`.
- Wick ratio được tính trên candle có range >0: upper/lower wick chia candle range; candle range 0 trả 0.

### 4.8. Volume và trade activity

- Baseline gồm các block không chồng lấn cùng độ dài nằm trong 60 nến trước W15.
- `rvol_n = sum(Q in Wn) / median(sum(Q) của baseline blocks n)`.
- `activity_n = sum(N in Wn) / median(sum(N) của baseline blocks n)`.
- Median baseline <=0 làm component unavailable; không default thành 0 hoặc 1.

## 5. Feature vector và score mapping

Raw vector phải lưu đủ W5/W10/W15 cho audit fixture. Score 0–100 không dùng min/max của chính replay row.

- Mỗi magnitude feature liên tục được map bằng empirical CDF từ **calibration split duy nhất** theo liquidity/volatility bucket.
- Mapping được freeze/version hóa trước khi chạy holdout; out-of-range clamp 0/100.
- Efficiency, R², progressive ratio và structure vốn trong `[0,1]`, map tuyến tính 0–100 sau khi áp direction-consistency gate.
- Pullback và single-candle contribution là quality/veto feature: giá trị tăng không được làm score tăng.
- Tổng score giữ trọng số nghiệp vụ 25/20/15/15/10/10/5. `Regression Fit` là gate/quality modifier trong Slope component, không thêm trọng số thứ tám.
- W5 là primary early-detection window. W10 cùng chiều thì xác nhận, neutral thì không cộng xác nhận nhưng không veto, đối nghịch thì veto. W15 chỉ modifier, không hard gate.

Canonical reference math dùng IEEE-754 binary64 cho `ln/exp` trong offline reference và production, với absolute tolerance `1e-12` cho raw log features; Decimal vẫn dùng cho parsing/OHLC/accounting ratios không cần transcendental functions.

Production cutoffs, bucket boundaries, veto limits và consecutive-confirmation count chưa được hard-code tại T0; chúng là output có kiểm soát của T2.

## 6. Reason codes T0

`TREND_INSUFFICIENT_WARMUP`, `TREND_CANDLE_GAP`, `TREND_DUPLICATE_CANDLE`, `TREND_OPEN_OR_FUTURE_CANDLE`, `TREND_INVALID_OHLC`, `TREND_BASELINE_UNAVAILABLE`, `TREND_DIRECTION_CONFLICT`, `TREND_SINGLE_CANDLE_DOMINANCE`, `TREND_PULLBACK_BREAK`, `TREND_EXECUTION_VETO`, `TREND_REST_MISMATCH`, `TREND_SCORE_BELOW_CONFIRMATION`.

## 7. T0 invariants

- Nhân toàn bộ OHLC với hằng số dương không đổi direction, R², efficiency, progressive ratio hoặc structure.
- Đảo chuỗi log-return quanh giá gốc phải đổi UP↔DOWN và giữ magnitude trong tolerance.
- Append candle tương lai không được thay kết quả evaluation cũ.
- Shuffle input phải bị reject hoặc sort theo contract trước evaluation; duplicate không được silently overwrite.
- Một single spike rồi hồi phải có low efficiency/pullback cao hoặc single-candle veto.
- Không metric unavailable nào được biến thành zero để làm candidate hợp lệ.

## 8. Quyết định còn cần evidence, không phải quyết định mở về công thức

- Threshold CDF, score confirmation và veto production.
- Liquidity/volatility bucket boundaries.
- Precision/recall/delay target đạt được trên dataset thực tế.

Các giá trị này chỉ được chốt bằng protocol T0/T2, không chọn bằng cảm tính.
