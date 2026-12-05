# T2 historical REST backfill và causal replay

## Mục tiêu

Thay việc chờ live collection để tìm các lớp trend hiếm bằng dữ liệu nến 1m công khai của Binance
USDⓈ-M Futures. Backfill không cần API key, không đặt lệnh và không thay đổi periodic report.

## Chạy backfill

```powershell
python scripts/backfill_trend_t2_dataset.py --days 7 --symbols 20
```

Có thể cố định exclusive UTC end để run tái lập được:

```powershell
python scripts/backfill_trend_t2_dataset.py `
  --days 7 `
  --symbols 20 `
  --end 2026-12-06T00:00:00Z
```

Pipeline tiếp theo:

```powershell
python scripts/prepare_trend_t2_calibration.py .t2-data/<historical-run>
python scripts/create_trend_t2_label_packet.py `
  .t2-data/<historical-run> `
  --output .t2-data/<historical-run>/labeling-deficit-v1 `
  --deficits .t2-data/t2-label-corpus-v1.json
```

## Contract

- Chỉ endpoint public allow-listed `/fapi/v1/klines`, `/fapi/v1/exchangeInfo` và
  `/fapi/v1/ticker/24hr`.
- Mỗi symbol có 75 nến warm-up trước evaluation đầu tiên.
- Replay tạo một evaluation cho từng closed minute theo thứ tự tăng dần; không đọc future candle.
- Artifact thô giữ evaluation từng phút. Bước mining materialize feature snapshot mỗi 5 phút để giới
  hạn CPU; mỗi snapshot vẫn chứa đủ 75 nến 1m và reviewer vẫn xem toàn bộ diễn biến 1m.
- Split theo block thời gian 60/20/20 sau khi trừ hai purge gap 90 phút.
- Manifest ghi `acquisition_mode=HISTORICAL_REST_REPLAY` và checksum cho mọi artifact.
- Historical kline không chứa historical book/mark/funding. Các trường execution được đánh dấu proxy;
  chỉ trend features và volume/trade activity được dùng cho labeling/mining.
- Holdout không được dùng để tune threshold hoặc mining ground truth.

## Vai trò của live test

Live smoke 15–30 phút chỉ xác minh scheduler, nến đóng, retry/rate-limit và Telegram. T5 shadow 6 giờ
vẫn là gate vận hành trước production nhưng không còn chặn quá trình thu calibration labels.
