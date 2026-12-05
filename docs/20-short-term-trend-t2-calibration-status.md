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

## T2.2 — Dataset 6 giờ ngày 2026-12-05

Capture `.t2-data/t2-6h-20261204T202602Z` đã được xác minh `COMPLETE`: 360 chu kỳ,
20 symbol, 7.200 execution snapshot, 8.680 candle, không rejection và checksum khớp.

`scripts/prepare_trend_t2_calibration.py` thực hiện validation, split thời gian causal
60/20/20, tính 7.200 T1 feature snapshot, fit liquidity/volatility bucket và empirical CDF chỉ
từ calibration split. Output cục bộ nằm trong `prepared-v1/` cạnh capture.

Kết quả vẫn **NO-GO** với blocker
`MISSING_REVIEWED_LABELS_FOR_THRESHOLD_AND_HOLDOUT`: capture không có nhãn reviewer nên không
được phép chọn threshold, tính precision/recall, audit holdout hoặc phát hành production scorer.
Tick size trong draft mới là observed decimal quantum, chưa phải exchange filter chính thức;
đây cũng là input phải thay thế trước production artifact.

## T2.3 — Blind dual-review và threshold gate

Packet blind 6 giờ chứa 60 interval không overlap: 20 calibration, 20 validation và 20
holdout; mỗi interval có 60 nến pre-roll và 30 nến review. Capture ngắn không thể tạo 120
interval không overlap trong ba split nên packet không được nhân bản để đạt số lượng giả.

Hai reviewer độc lập đã gán đủ 60 mẫu. Raw agreement đạt `95%`, Cohen's kappa đạt `0.8730`
và vượt gate `0.70`. Ba bất đồng được adjudicate sau khi tính kappa. Consensus cuối gồm 46
`NO_TREND`, 9 `CHOP`, 2 `DOWN`, 2 `SPIKE_REVERSAL`, 1 `UP`, 0 `INSUFFICIENT`.

Minimum per-class của contract T0 không đạt. Vì vậy threshold selection trả `BLOCKED /
INSUFFICIENT_PER_CLASS_LABELS`; không có threshold được freeze và holdout vẫn niêm phong với
`NOT_RUN / NO_FROZEN_VALIDATION_THRESHOLD`. Đây là kết quả fail-closed, không phải lỗi chạy
tooling và không được phép hạ minimum target chỉ để phát hành scorer.

T2.3 labeling packet dùng 60 interval blind, cân bằng 20 interval cho mỗi temporal split và
15 mining hint cho từng nhóm UP/DOWN/spike-chop/neutral. Mỗi interval chứa đúng 60 candle
pre-roll và 30 candle review, không overlap cùng symbol. Mining hint nằm riêng trong manifest,
không xuất hiện trong packet reviewer. Với capture chỉ 6 giờ, validation và holdout mỗi phần chỉ
có 72 phút; vì vậy không thể tạo 120 interval không overlap. Packet 60 mẫu là mức khả thi hiện
tại và vẫn có thể không đạt minimum per-class sau khi reviewer gán nhãn; trường hợp đó T2 giữ
`NO_GO`.

## T2.4 — Historical REST backfill

Ngày 2026-12-06, calibration acquisition chuyển sang historical public REST + causal replay để
không phải chờ wall-clock. Run integration `.t2-data/t2-historical-1d-20261205T170000Z` hoàn
tất trong vài giây với 1.440 cycle, 20 symbol, 30.280 candle, 28.800 raw evaluation, không
rejection và validation `valid=true`.

Historical split áp dụng hai purge gap 90 phút. Mining snapshot được materialize mỗi 5 phút nhưng
mỗi sample vẫn chứa 75 nến 1m causal. Deficit packet tạo được 60 sample với quota 21 UP candidate,
15 DOWN candidate, 24 spike/chop candidate và 0 neutral. Đây mới là mining evidence; chưa phải
reviewed label và không thay đổi trạng thái threshold `BLOCKED`.

Historical kline không có book/mark/funding snapshot. Liquidity dùng proxy tổng quote volume 5
phút và được đánh dấu rõ trong row/manifest; các field execution proxy không được dùng để tuyên bố
execution quality hoặc production readiness. Live smoke 15–30 phút và T5 shadow 6 giờ vẫn là các
gate vận hành riêng.

## T2.5 — Historical dual-review và corpus v2

Packet historical v1 bị loại trước review vì audit phát hiện 9/60 interval overlap với corpus cũ.
Generator đã bổ sung `--exclude-packet`; packet v2 đủ 60 mẫu, exclude 120 interval cũ và overlap bằng
0. Vòng review đầu đạt raw agreement `0.7667`, kappa `0.6829`, dưới gate `0.70`; không adjudicate để
nâng điểm giả tạo.

Diagnosis cho thấy 14 bất đồng đều do phạm vi `SPIKE_REVERSAL`. Sau clarification SR-1..SR-7, hai
reviewer re-review độc lập toàn bộ packet và đạt agreement `60/60`, kappa `1.0000`. Consensus gồm 26
`NO_TREND`, 18 `CHOP`, 13 `DOWN`, 2 `UP`, 1 `SPIKE_REVERSAL`.

Corpus v2 có 200 mẫu: UP 3, DOWN 21, SPIKE_REVERSAL 14, CHOP 34, NO_TREND 108 và INSUFFICIENT 20.
Shortage còn UP 37, DOWN 19, SPIKE_REVERSAL 26, CHOP 6. Minimum gate và threshold selection vẫn
`BLOCKED`; holdout `NOT_RUN`, production `NO_GO`.

## T2.6 — Historical block thứ hai và corpus v3

Block `.t2-data/t2-historical-7d-20261128T174800Z` không overlap block trước: 10.080 cycle,
20 symbol và 39.600 snapshot. Packet deficit loại trừ 180 interval consensus cũ, có 60 sample và
overlap bằng 0. Quota mining gồm 27 UP candidate, 12 DOWN candidate, 21 spike/chop candidate và 0
neutral.

Dual-review đạt agreement `59/60`, kappa `0.97358`. Bất đồng duy nhất là ADAUSDT có raw MAD sigma
bằng 0; adjudication chốt `CHOP` vì feature contract cho phép sigma 0 và dùng tick-floor. Consensus
gồm 26 NO_TREND, 25 CHOP, 7 DOWN, 2 UP, 0 SPIKE_REVERSAL.

Corpus v3 có 260 mẫu: UP 5, DOWN 28, SPIKE_REVERSAL 14, CHOP 59, NO_TREND 134 và INSUFFICIENT
20. Shortage còn UP 35, DOWN 12, SPIKE_REVERSAL 26; các lớp khác đã đạt. Minimum gate và threshold
selection tiếp tục `BLOCKED`.

Blocker kỹ thuật trước threshold freeze: offline calibration hiện dùng observed decimal quantum làm
tick-floor, trong khi production contract yêu cầu tick size từ `exchangeInfo`. Phải lưu và sử dụng
PRICE_FILTER.tickSize theo symbol trong historical artifact trước khi freeze threshold.

## Owner-reference v2 — 5 mẫu ngày 2026-12-05

Năm mẫu owner được lưu tách khỏi calibration/validation/holdout và replay causal bằng tickSize từ
`exchangeInfo`. Kết quả strict expected-window ban đầu: OUSDT UP đạt; CKBUSDT UP trễ 2 phút;
STRKUSDT UP trễ 1 phút; ZEREBROUSDT DOWN mạnh được phát hiện sớm 4 phút và tiếp tục qualify trong
expected window. Mẫu ZEREBROUSDT DOWN thứ hai chưa hợp lệ làm acceptance: close từ 0.022918 tại
12:29 lên 0.023919 tại 15:02, return `+4.3677%`, và W5/W10/W15 tại 12:34–12:35 đều UP, trái với
expected direction DOWN. Cần owner xác nhận lại interval trước khi điều chỉnh detector.

Không hạ threshold hoặc hard-code symbol/time để ép năm mẫu pass. Trend chậm CKB/STRK cho thấy cần
thiết kế watch/accumulation state riêng nếu owner giữ nguyên expected windows; thay đổi này phải được
đánh giá false-positive trên corpus trước khi production.

