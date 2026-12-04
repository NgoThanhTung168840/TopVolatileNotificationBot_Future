# T5 — Shadow, canary, pilot và rollback runbook

Trạng thái hiện tại: **NOT_RUN / PRODUCTION NO-GO**

## 1. Nguyên tắc an toàn

- `TREND_ALERT_ENABLED=false` và `RAPID_MOVE_ENABLED=false` là mặc định bắt buộc.
- Shadow không gửi Telegram, không commit production alert state và không đặt lệnh.
- Evidence replay/accelerated không được đổi live gate thành `PASS`.
- Không lưu raw candle/tick, token, chat ID hoặc URL chứa token trong evidence/log dài hạn.
- Periodic report 5 phút luôn được ưu tiên; khác biệt control/joint là P0 và rollback ngay.

## 2. Evidence status

`NOT_RUN`, `RUNNING`, `PASS`, `FAIL`, `BLOCKED` là các status duy nhất. Chỉ `PASS` được tính hoàn tất; `BLOCKED` không phải PASS.

## 3. Cổng bắt buộc

### G1 — Repository/config

- Full lint/type/security/build/test đạt trên commit candidate.
- Legacy Rapid và Trend production send disabled.
- Shadow flag tách production-send flag và fail-closed.
- Không secret/raw history/reviewer packet được commit.

### G2 — Shadow 6 giờ thật

- Ít nhất 6 giờ wall-clock liên tục trên tối thiểu 20 symbol.
- Ghi aggregate counter, latency histogram, candidate/confirmed/veto counts và resource headroom, không raw ticks.
- Periodic control/joint không có behavioral difference.
- Không thay thế bằng replay nhanh hoặc fake clock.

### G3 — Live reconciliation

- Tối thiểu 30 candidate live gồm UP, DOWN và rejected spike/chop nếu thị trường cung cấp.
- Mỗi record có boundary, expected/actual state, score components, verification, reviewer outcome và discrepancy.
- Không đủ phân bố thì `BLOCKED`; synthetic row không được tính live.

### G4 — Telegram test-chat canary

- Chỉ chạy sau approval riêng với token/chat test ngoài Git/log.
- Xác minh escaping, length, timestamp, rate/retry, ambiguous send và commit-on-success.
- Chưa có token/test chat thì `BLOCKED`.

### G5 — Fault/rollback drills

- WebSocket disconnect/stale/24h rotation.
- REST timeout/429/418.
- Telegram timeout/429/ambiguous.
- Restart ở FORMING/CONFIRMED/WEAKENING; token rotation và emergency disable.
- Mỗi drill chứng minh periodic report không đổi.

### G6 — Pilot 3–7 ngày

- Chỉ mở sau G1–G5 PASS và owner duyệt phạm vi.
- Giới hạn test chat/symbol/rate; theo dõi false positive, delay, alert volume, resource use và duplicate.
- Threshold drift hoặc contract mismatch đưa pilot về disabled/shadow.

### G7 — Production approval

- G1–G6 PASS, evidence checksum khớp commit và owner duyệt bằng văn bản.
- Feature vẫn disabled tới lần deploy được duyệt.

## 4. Kill switch và rollback

1. Đặt `TREND_ALERT_ENABLED=false`; giữ periodic nếu health tốt.
2. Dừng dequeue/verification mới; bounded drain hoặc cancel theo shutdown deadline.
3. Không commit pending/ambiguous Telegram state thành sent.
4. Xác nhận không còn trend task, REST slot hoặc send lock.
5. Lưu aggregate counters, commit/config version và reason, không raw payload/secret.
6. Nếu isolation không chắc chắn, dừng service và restart với Trend/Rapid disabled.

Rollback đạt khi periodic trở về control-equivalent, trend runtime không active và effective config disabled.

## 5. Decision matrix

| Tình huống | Hành động |
|---|---|
| Shadow discrepancy/look-ahead | FAIL, quay lại T1/T2 |
| Periodic regression | P0, rollback ngay |
| Alert volume vượt cap | Disable send, giữ shadow điều tra |
| Kappa/dataset contract đổi | Version mới, mở lại T0/T2 |
| Telegram ambiguous | Không retry mù; operator review |
| Binance 418 | Mở circuit, dừng request, không bypass |
| Thiếu live time/token/approval | BLOCKED, production NO-GO |

## 6. Artifact/retention

- Evidence theo `tests/fixtures/short_term_trend/manifests/t5-evidence.schema.json`.
- Template tại `docs/evidence/trend-t5-evidence-template.json` giữ live gates `NOT_RUN/BLOCKED`.
- Chỉ commit summary/checksum/result/reviewer decision; raw capture ngoài Git và xóa theo retention.
- Evidence ghi commit SHA, config fingerprint, UTC interval, wall-clock duration và reviewer.

## 7. Trạng thái hiện tại

Chưa có shadow 6h, 30 live reconciliation, Telegram canary hoặc pilot 3–7 ngày; production là **NO-GO**.

## 8. Quy trình tạo evidence bằng tooling

Module `top_futures_notification_bot.trend_t5_evidence` chỉ nhận các summary đã được
operator kiểm tra. Module không gọi Binance/Telegram, không lưu candle và không thể biến
replay/fixture thành live evidence.

1. Chạy candidate commit với `TREND_ALERT_ENABLED=false`, thu aggregate shadow ngoài Git.
2. Mỗi artifact được chuẩn hóa, băm SHA-256 và review; gate `PASS` bắt buộc có checksum và
   reviewer. Không đưa token, chat ID, raw candle hoặc URL có token vào input.
3. Gọi `summarize_shadow()` cho các đoạn chạy liên tục. Chỉ các counter/timestamp/latency
   aggregate được trả về.
4. Gọi `evaluate_gates()` với commit SHA, config fingerprint và summary từng gate; ghi kết
   quả JSON theo schema. Thiếu input được giữ `NOT_RUN` hoặc `BLOCKED`.
5. Kiểm tra `production_decision`. Chỉ `GO` khi cả bảy gate `PASS`; tuy vậy việc deploy/bật
   flag vẫn là thao tác riêng cần owner duyệt. Tool không thay đổi config hoặc gửi Telegram.

Các giới hạn được kiểm tra tự động: shadow thật >=6 giờ và >=20 symbol, periodic difference
bằng 0; reconciliation >=30 mẫu có UP/DOWN/rejected spike-chop và dual review đầy đủ; pilot
thật từ 3 đến 7 ngày; G1-G5 phải PASS trước pilot và G1-G6 phải PASS trước owner approval.

Shadow và pilot phải cung cấp các segment có ID duy nhất, theo thứ tự và liền nhau chính xác;
gap, overlap hoặc lặp ID bị từ chối. G4 phải có kết quả typed cho escaping/length/timestamp,
rate-retry, ambiguous-no-commit và success-commit. G5 phải đủ toàn bộ ma trận WS, REST,
Telegram, restart, token rotation và emergency disable. Pilot còn yêu cầu không duplicate,
delivery failure, SLO breach, resource-isolation failure, periodic difference hoặc threshold
drift và tối thiểu 30 alert được review.

Pilot phải tham chiếu một artifact threshold đã duyệt, gồm precision tối thiểu, false-positive
rate tối đa, missed-trend rate tối đa, alert/ngày tối đa và drift tối đa cho từng tổ hợp
liquidity/volatility bucket. Evidence phải chứa confusion counts có thể tính lại, số opportunity
được review và tối thiểu 10 mẫu cho mỗi bucket được khai báo. Thiếu bucket sample, threshold
approval/hash, hoặc metric vượt biên đều trả `BLOCKED`; không lấy metric holdout thay live.

Coverage symbol của shadow là số nhỏ nhất trong mọi segment, không phải số lớn nhất. Do đó một
segment tụt dưới 20 symbol không thể được che bởi segment khác có universe lớn hơn.

G1 chỉ có thể PASS khi dependency evidence xác nhận T2 có serialized frozen scorer đầy đủ
(CDF, bucket, veto/execution policy) và T4 production readiness cùng commit, config fingerprint
và scorer hash. Một lifecycle-only artifact hoặc map do operator tự khai không đủ điều kiện.

Lệnh kiểm thử độc lập từ repository root (đã cấu hình `pythonpath = ["src"]`):

```powershell
python -m pytest tests/test_trend_t5_contract.py tests/test_trend_t5_evidence.py
```

Trong trạng thái repository hiện tại, T2 thiếu frozen production scorer và T4 ghi rõ
production unavailable. Vì vậy operator phải để G1/T2-T4 dependency là `NO_GO` hoặc
`BLOCKED`; không được tự điền `PASS` từ fixture test.
