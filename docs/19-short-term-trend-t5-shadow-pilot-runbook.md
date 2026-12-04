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

### G2 — Shadow 24 giờ thật

- Ít nhất 24 giờ wall-clock trên tối thiểu 20 symbol.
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

Chưa có shadow 24h, 30 live reconciliation, Telegram canary hoặc pilot 3–7 ngày; production là **NO-GO**.
