# Đặc tả nghiệp vụ Short-Term Persistent Trend Alert

Trạng thái: **ĐÃ CHỐT VỀ PHƯƠNG PHÁP NGHIỆP VỤ; CHƯA DUYỆT TRIỂN KHAI CODE**  
Ngày chốt: 2026-12-04, Asia/Bangkok

## 1. Mục tiêu

Phát hiện sớm một symbol USDT PERPETUAL đang hình thành xu hướng tăng hoặc giảm tương đối đều trong khoảng ngắn. Đây không phải detector một cú giật giá, không phải mô hình trend dài hạn và không đưa tín hiệu LONG/SHORT.

Luồng này độc lập với `Periodic Opportunity Report`. Báo cáo Top 3 vẫn REST-first, chạy sau mỗi mốc 5 phút và giữ nguyên Opportunity Score, Top 20, Top 3, NEW/UP/DOWN/HOLD, streak và Telegram output hiện hành.

## 2. Ngoài phạm vi

- Không có `IMPULSE Alert`.
- Không cảnh báo chỉ vì một nến hoặc rolling return đạt ±15%/±20%.
- Không còn level `EXTREME`, `CRITICAL` hoặc nâng cấp EXTREME→CRITICAL.
- Không dự đoán giá tương lai, xác suất thắng, mục tiêu giá hoặc điểm vào lệnh.
- Không đặt/sửa/hủy lệnh, không dùng Binance API key và không gọi account/trading endpoint.
- Không lưu tick, candle history hoặc alert history nghiệp vụ dài hạn.

## 3. Universe và dữ liệu

- Universe: `quoteAsset=USDT`, `contractType=PERPETUAL`, `status=TRADING` từ `exchangeInfo`.
- Dữ liệu chính: nến 1 phút và trạng thái nến hiện hành từ public Binance USDⓈ-M market data.
- WebSocket cập nhật dữ liệu gần thời gian thực và kích hoạt đánh giá candidate.
- Public REST xác minh chuỗi nến, `bookTicker`, Mark Price và universe trước khi gửi.
- Đánh giá đồng thời cửa sổ trượt 5, 10 và 15 phút. Cửa sổ 5m phát hiện hình thành; 10m xác nhận duy trì; 15m hỗ trợ độ bền nhưng không phải hard gate.
- Không được dùng dữ liệu tương lai. Replay tại timestamp `t` chỉ được dùng dữ liệu đã tồn tại tại `t`.
- Sau restart/reconnect/gap phải warm-up đủ chuỗi liên tục; không phát alert hồi tố từ backfill.

## 4. Nguyên tắc nhận diện

Không dùng một tỷ lệ return tuyệt đối làm điều kiện chính. Mỗi chiều phải được đánh giá đối xứng bằng:

1. **Regression Slope Strength:** độ dốc hồi quy tuyến tính của log-price, chuẩn hóa theo ATR hoặc volatility baseline của symbol.
2. **Regression Fit:** `R²` đo mức độ giá bám theo hướng đi thay vì dao động hỗn loạn.
3. **Directional Efficiency:**

   `abs(Close_end - Close_start) / sum(abs(Close_i - Close_(i-1)))`.

4. **Progressive Close Ratio:** tỷ lệ bước close-to-close tiến theo hướng trend; không chỉ đếm màu nến.
5. **Short-Term Market Structure:** higher-high/higher-low cho chiều tăng; lower-high/lower-low cho chiều giảm.
6. **Return/Volatility Strength:** net return chuẩn hóa theo biến động riêng của symbol.
7. **Pullback Quality:** nhịp ngược hướng không phá cấu trúc, không hồi sâu bất thường và nhỏ hơn nhịp thuận hướng trước đó.
8. **Volume/Trade Confirmation:** RVOL, trade activity và xu hướng volume hỗ trợ độ tin cậy nhưng không phải hard gate tuyệt đối.
9. **Execution Quality:** spread, top-book liquidity, freshness và độ lệch Last–Mark.

Một vài nến ngược hướng nhỏ không hủy trend. Nhiều nến cùng màu cũng không đủ xác nhận nếu slope yếu, đường giá nhiễu, thanh khoản kém hoặc cấu trúc đã bị phá.

## 5. Chống nhầm liquidation spike

`Single-Candle Contribution = abs(move lớn nhất của một nến) / abs(net move của cửa sổ)`.

- Trước confirmation, một nến đóng góp quá 50–60% net move phải giảm mạnh điểm hoặc veto candidate; ngưỡng chính xác được chốt sau calibration.
- Spike hồi nhanh, wick bất thường, retracement phá cấu trúc, Last–Mark lệch lớn hoặc spread mở rộng không được xác nhận thành trend.
- Một nến lớn xuất hiện sau khi trend đã được xác nhận có thể làm trạng thái chuyển `ACCELERATING`, nhưng không tự động tạo alert nếu các gate khác thất bại.
- Bot không cần kết luận nguyên nhân có phải liquidation; bot chỉ xác nhận chuyển động phân bố qua nhiều nến và duy trì thành xu hướng.

## 6. Short-Term Trend Score

Baseline:

`25% Slope Strength + 20% Directional Efficiency + 15% Progressive Close Ratio + 15% Market Structure + 10% Return/Volatility Strength + 10% Volume/Trade Confirmation + 5% Execution Quality`

Giá trị khởi đầu để calibration, chưa phải production constant cuối cùng:

- Efficiency 5m mục tiêu từ `0.60`.
- Efficiency 10m mục tiêu từ `0.65`; hướng 10m không được đối nghịch với 5m.
- 15m chỉ cộng/trừ độ tin cậy.
- Progressive Close tối thiểu 4/6 bước gần nhất hoặc 7/10 bước; bước ngược hướng phải nhỏ hơn đáng kể bước thuận hướng trung bình.
- Candidate dự kiến được xác nhận từ score 70–75, qua toàn bộ veto gate và tồn tại qua 2–3 lần đánh giá liên tiếp.

Production threshold chỉ được duyệt sau replay có nhãn và báo cáo precision, recall, false-positive rate cùng detection delay.

## 7. State machine

`NEUTRAL → FORMING → CONFIRMED_UP/CONFIRMED_DOWN → ACCELERATING → WEAKENING → ENDED → NEUTRAL`

- `FORMING`: theo dõi nội bộ, không gửi Telegram.
- Chỉ gửi lần đầu khi chuyển sang `CONFIRMED_UP` hoặc `CONFIRMED_DOWN` và REST verification thành công.
- Cập nhật `ACCELERATING` mặc định tắt; chỉ bật sau pilot nếu chứng minh không gây spam.
- Một nến ngược hướng không làm đảo chiều. Chiều mới chỉ được xác nhận sau khi trend cũ kết thúc và candidate mới qua đầy đủ gate.
- `WEAKENING` khi slope/efficiency/activity giảm hoặc pullback đe dọa cấu trúc.
- `ENDED` khi structure break hoặc điều kiện kết thúc deterministic được thỏa.
- Cooldown, dedup và re-arm theo vòng đời trend, không theo return 60 giây.
- Telegram send fail không commit trạng thái đã gửi.

## 8. REST verification và cô lập tài nguyên

Trước khi gửi phải xác minh:

1. Symbol vẫn thuộc universe.
2. Chuỗi nến 1m liên tục, đúng timestamp và không stale.
3. Bid/ask hợp lệ, spread trong gate và top-book liquidity đủ mức.
4. Mark Price hợp lệ và Last–Mark không lệch bất thường.
5. Score tính lại trên snapshot nhất quán vẫn đạt confirmation threshold.
6. Timeout, 429/418, schema mismatch hoặc dữ liệu mâu thuẫn đều fail-closed.

Candidate queue, concurrency, REST budget và Telegram rate phải bounded. Periodic report luôn được ưu tiên; Trend Alert không được thay đổi schedule, score, rank, streak, state hoặc delivery của report 5 phút.

## 9. Telegram output

Thông báo riêng, không chờ mốc 5 phút, tối thiểu gồm:

- `XU HƯỚNG NGẮN HẠN ĐƯỢC XÁC NHẬN`.
- Symbol; `TĂNG` hoặc `GIẢM`; trạng thái `CONFIRMED`.
- Trend Score; Return 5m/10m/15m.
- Slope strength, efficiency và progressive close ratio.
- RVOL/trade activity, Last, Mark, spread và data age.
- UTC/Asia-Bangkok timestamp, link Futures và disclaimer không phải khuyến nghị giao dịch.

Không hiển thị xác suất thắng, mục tiêu giá, điểm vào lệnh hoặc wording chắc chắn về tương lai.

## 10. Tiêu chí chấp nhận

- Replay trend tăng đều và giảm đều phải phát hiện đối xứng, trước đoạn tăng tốc cuối nếu dữ liệu cho phép.
- Chuỗi có vài nến ngược hướng nhỏ vẫn được xác nhận khi slope, efficiency và cấu trúc hợp lệ.
- Spike một nến rồi hồi, single-candle dominance, wick/retracement bất thường hoặc structure break không tạo `CONFIRMED`.
- Replay hoàn toàn causal, deterministic và không look-ahead.
- Calibration report có confusion matrix, precision, recall, false-positive rate và detection-delay percentiles.
- Restart/reconnect/gap không tạo alert giả; warm-up được kiểm thử.
- Queue, task, memory, REST weight và Telegram rate luôn bounded.
- Regression chứng minh Periodic Opportunity Report giữ nguyên mọi hành vi nghiệp vụ.

## 11. Quyết định đã chốt

1. Chỉ phát hiện short-term persistent trend; không có impulse detector.
2. Nến 1m là dữ liệu chính; cửa sổ 5m/10m/15m.
3. WebSocket cho phát hiện sớm; REST cho verification.
4. Không bắt buộc nến cùng màu và không dùng absolute return làm cổng chính.
5. 15m là hỗ trợ, không phải hard gate.
6. Threshold số cuối cùng phải được calibration trước khi coding production behavior.
7. Luồng báo cáo 5 phút giữ nguyên và độc lập tuyệt đối.
