# T2 — Score, veto, calibration và replay

Trạng thái: **OFFLINE COMPONENT COMPLETE — PRODUCTION NO-GO**

## Phạm vi đã triển khai

- Scoring thuần, deterministic theo trọng số đã duyệt `25/20/15/15/10/10/5`.
- W5 primary; W10 ngược chiều veto; W15 chỉ modifier. Regression fit vừa là modifier vừa là gate.
- Empirical CDF chỉ học từ calibration split, phân theo liquidity/volatility bucket, có version và fingerprint bất biến.
- Execution, single-candle dominance, pullback và regression-fit veto theo policy được calibration; thiếu execution evidence thì fail-closed.
- Chọn threshold chỉ trên validation theo thứ tự: đạt precision floor, giảm P90 delay, tăng recall; luôn báo sensitivity `-5/0/+5`.
- Holdout chỉ có API audit một threshold đã freeze; continuous corpus không được dùng để fit hoặc chọn threshold.
- Metrics gồm confusion counts, precision, recall, FPR, precision từng chiều, spike rejection, median/P90 delay và bootstrap precision CI.

## Quyết định evidence hiện tại

Dataset T0 `.t0-data/full-v1` là dữ liệu ignored/read-only và không được đưa vào Git. Evidence hiện có không chứa snapshot execution lịch sử cần thiết (spread, Last–Mark và freshness) để tính component Execution Quality và chạy veto execution một cách trung thực.

Vì vậy T2 **không phát hành production threshold, bucket boundary hoặc veto cutoff**. Không được nối Telegram/runtime bằng threshold tạm. Dual-review/kappa của T0 đã hoàn tất; cần bổ sung execution snapshots causal và chạy lại calibration/validation/holdout protocol trước khi đổi trạng thái.

## Lệnh kiểm thử

```powershell
$env:PYTHONPATH = (Join-Path (Get-Location) 'src')
..\..\.venv\Scripts\python.exe -m pytest -q tests\test_trend_calibration.py
..\..\.venv\Scripts\ruff.exe check src\top_futures_notification_bot\trend_calibration.py tests\test_trend_calibration.py
..\..\.venv\Scripts\python.exe -m mypy src\top_futures_notification_bot\trend_calibration.py
```

