# Rapid Move R4 — Canary, pilot và rollback runbook

## 1. Trạng thái phát hành

`RAPID_MOVE_ENABLED=false` là cấu hình bắt buộc của release candidate. Repository gates và accelerated soak không thay thế live reconciliation, dry-run 24 giờ, Telegram test-chat canary hoặc phê duyệt của owner.

Production là **NO-GO** cho tới khi mọi evidence bắt buộc có trạng thái `PASS`. `NOT_RUN`, `BLOCKED` hoặc `FAIL` đều là NO-GO.

## 2. Acceptance thresholds đã đóng băng

| Chỉ số | Ngưỡng |
|---|---:|
| Queue depth | `<=100` |
| Verification workers | `<=4` |
| Ring items/symbol | `<=120` |
| Telegram alerts | `<=6/minute`, timeout mơ hồ vẫn tính |
| Request-weight headroom | `>=25%` |
| Accelerated E2E p95 với fake transport | `<1s` |
| Tracemalloc end growth | `<5 MiB` |
| Tracemalloc peak above baseline | `<20 MiB` |
| Live reconciliation | `30/30` exact |
| Dry-run thực | `>=24h` |

Ngưỡng không được nới sau khi chạy. Thay đổi ngưỡng cần approval mới và chạy lại toàn bộ evidence.

## 3. Trình tự canary/pilot

1. Ghi commit, config đã redacted, môi trường, lệnh và người thực hiện vào template evidence.
2. Chạy live reconciliation read-only; tool không nhận Telegram token và không ghi raw frame.
3. Chạy dry-run thật tối thiểu 24 giờ; xác minh rotation, reconnect, periodic schedule, memory/task/log bounds.
4. Dùng test-chat riêng để chạy canary Telegram; ghi nhận timeout có thể tạo duplicate vì Telegram không có idempotency key.
5. Diễn tập 429, 418, stale data, disconnect, token rotation và rollback.
6. Chỉ owner mới được đổi `RAPID_MOVE_ENABLED=true` sau khi review evidence.

Không backfill alert sau startup/reconnect. Hệ thống phải warm-up đủ reference và ba confirmation mới.

## 4. Kill switch và rollback

1. Đặt `RAPID_MOVE_ENABLED=false`.
2. Restart service có kiểm soát; xác minh không còn task `rapid-ws-client`, `rapid-worker-*`, `rapid-market-snapshot`.
3. Giữ periodic bot hoạt động và kiểm tra report/state không đổi.
4. Không replay queue hoặc alert cũ. Queue/transient detector bị xóa qua restart/reconnect.
5. Nếu Telegram timeout đã xảy ra, coi delivery là mơ hồ; không gửi bù tự động vì có thể duplicate.

## 5. Outage procedures

- **429:** rapid dừng trước headroom, tôn trọng Retry-After/deadline; periodic có ưu tiên tuyệt đối.
- **418:** circuit chung hủy request đang chạy và chặn request mới đủ cooldown; không bypass bằng client khác.
- **Telegram:** không commit state khi fail; ambiguous timeout tính vào cap; kiểm tra test-chat trước resume.
- **Stale/schema:** fail-closed, không alert; admin alert dùng redaction/cooldown.
- **Reconnect/rotation:** xóa ring/confirmation/queue của generation cũ, warm-up lại, không backfill.
- **Overload:** queue giữ tối đa 100, deterministic priority/coalesce/eviction; không tăng workers quá 4.
- **Token rotation:** disable Rapid, rotate secret ngoài Git/log, restart, test admin/test-chat, rồi xin approval enable lại.

## 6. Lệnh live reconciliation

Chỉ public Binance WSS, không API key, không Telegram:

```text
python scripts/rapid_live_reconcile.py --symbols BTCUSDT,ETHUSDT --deadline-seconds 180 --i-understand-live-public-network
```

Output chỉ chứa sample ID, capture UTC, public source/schema, symbol, current/cutoff/reference event time, engine/oracle return, delta và validity; không chứa raw frame/price/token. Oracle chọn độc lập latest `E<=cutoff` trong tolerance, không dùng ring implementation của detector. Thất bại hoặc thiếu 30 sample là NO-GO.
