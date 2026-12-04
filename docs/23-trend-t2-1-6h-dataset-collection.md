# T2.1 — Thu dataset execution công khai trong 6 giờ

## Mục tiêu

Thu dữ liệu causal cần thiết để chạy lại T2 calibration mà không ảnh hưởng bot báo cáo 5 phút.
Collector là tiến trình độc lập, chỉ gọi public Binance USDⓈ-M Futures REST và không cần API key.

Phạm vi được duyệt là **tối đa 6 giờ liên tục**. Kết quả chỉ là `6-hour limited
validation`, không đại diện cho nhiều market regime.

## Dữ liệu

- Chọn cố định Top 20 `USDT PERPETUAL` có trạng thái `TRADING` theo quote volume 24h tại lúc bắt đầu.
- Mỗi phút lấy đúng 75 nến 1m đã đóng cho từng symbol. Collector dùng cửa sổ này để tự phục hồi
  gap nhưng chỉ ghi candle chưa xuất hiện.
- Mỗi chu kỳ lấy một all-market `bookTicker` và một all-market `premiumIndex`.
- Execution record chứa Last/Mark/Index, bid/ask/qty, spread, top-book notional,
  Last–Mark deviation, funding, basis, source timestamps và ages.
- `candle_cutoff_time_ms` là biên phút đóng; `evaluation_time_ms` là thời điểm snapshot REST
  thực sự được thu sau biên phút. Hai timestamp không được đồng nhất hoặc làm tròn ngược.
- Không gọi endpoint tài khoản, lệnh hoặc endpoint cần chữ ký.

Output mặc định nằm trong `.t2-data/t2-6h-<UTC>/` và không được Git theo dõi:

- `candles.jsonl`: candle deduplicated theo `(symbol, open_time_ms)`.
- `execution.jsonl`: một execution snapshot hợp lệ cho mỗi symbol/mỗi chu kỳ.
- `errors.jsonl`: symbol/reason bị loại, không chứa secret.
- `manifest.json`: thời gian, symbol, counts, trạng thái và SHA-256 từng file.

## Chạy collector

```powershell
python scripts/collect_trend_t2_dataset.py --hours 6 --symbols 20
```

Có thể chạy smoke ngắn trước khi chạy thật:

```powershell
python scripts/collect_trend_t2_dataset.py --hours 0.02 --symbols 20
```

Không chạy song song nhiều collector trên cùng một IP nếu bot chính cũng đang hoạt động. Collector
dùng headroom 25%, retry hữu hạn và dừng fail-closed khi gặp ban/rate-limit không thể phục hồi.

## Acceptance

- `manifest.status == COMPLETE`.
- Thời lượng quan sát xấp xỉ 6 giờ và không có gap chu kỳ không được giải trình.
- Có đúng 20 symbol duy nhất.
- Mỗi execution row tham chiếu đúng candle cuối đã đóng cùng evaluation time.
- Hash của ba file JSONL khớp manifest.
- Rejection rate được review trước calibration; không tự nội suy snapshot thiếu/stale.

Collector hoàn tất không tự chuyển T2 thành `GO`. Sau thu thập phải validate dataset, chia
calibration/validation/holdout, fit CDF/buckets/veto/threshold và chạy causal replay.

Contract T5 hiện cũng dùng cửa sổ shadow 6 giờ liên tục. Dù vậy, collector hoàn tất vẫn không tự
chuyển production sang `GO`: reconciliation, canary, fault drill, pilot và owner approval còn là
các gate độc lập.
