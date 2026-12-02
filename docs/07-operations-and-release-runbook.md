# Runbook vận hành, kiểm chứng và phát hành

## 1. Mục tiêu

Runbook mô tả cách đưa bot từ dry-run đến production mà không mở rộng thành bot giao dịch. Mọi thao tác production cần tài liệu nghiệp vụ và cổng duyệt tương ứng.

## 2. Môi trường

| Environment | Binance | Telegram | State/log |
|---|---|---|---|
| Unit/CI | Fixtures, không network mặc định | Fixtures | Ephemeral |
| Live smoke | Production public market data read-only | Tắt hoặc test chat | Operational only |
| Dry-run | Production public market data | Render ra console/redacted artifact | RAM; log ngắn hạn |
| Canary | Production public market data | Test/canary chat | RAM; log ngắn hạn |
| Production | Production public market data | Production chat | RAM; log theo retention |

Không cần Binance testnet vì bot chỉ đọc public production market data và không đặt lệnh.

## 3. Preflight mỗi lần khởi động

1. Validate typed config; bảo đảm không có Binance API key variable trong contract.
2. Kiểm tra clock sync và timezone display.
3. Kiểm tra DNS/TLS tới Binance và Telegram; không in token URL.
4. Call Binance server time và exchangeInfo; xác nhận universe không rỗng và REQUEST_WEIGHT limit.
5. Nếu Telegram enabled, gọi phương thức read-only phù hợp để xác nhận token/chat một cách redacted trước khi scheduler active.
6. Khởi tạo empty in-memory state; không backfill batch vừa qua.
7. Ghi `service_started` với version/config fingerprint không chứa secret.

## 4. Normal batch checklist

- Trigger tại `as_of+10s`.
- No-overlap lock acquired và `as_of` chưa sent trong process.
- Core dependencies success.
- Kline coverage ≥90%; từng candidate phải có 65/65 candle.
- Weight governor giữ ≥25% headroom.
- Book/premium/OI freshness hợp lệ.
- Render 0–3 candidates; policy/content checks pass.
- Telegram all parts success trước state commit.
- Batch duration <50s internal deadline và <60s SLO.

## 5. Incident response

### Binance 429

- Dừng phát request mới.
- Đọc `Retry-After`; retry chỉ nếu còn trong deadline/budget.
- Không gửi normal ranking nếu coverage không đạt.
- Tăng counter và alert khi lặp lại; xem xét workload khác cùng IP.

### Binance 418

- Cancel pending Binance requests; mở cooldown theo `Retry-After`.
- Không retry dồn dập, không đổi endpoint để né ban.
- Admin alert một lần theo cooldown; điều tra weight governor/IP sharing.

### Binance 5xx/timeout

- Retry idempotent theo 0.5s/1.0s+jitter, tối đa hai retry.
- Hết deadline thì fail batch; không gửi dữ liệu thiếu như normal report.

### Kline coverage dưới 90%

- Fail technical batch, không normal report/heartbeat “không candidate”.
- Admin alert nêu tỷ lệ và endpoint health, không dump symbol list dài/raw payload.

### Enrichment lỗi một phần

- Loại candidate lỗi với reason code.
- Nếu còn 0 candidate sau valid gates, gửi success heartbeat vì core batch vẫn hợp lệ.
- Không backfill hạng 21 trong version đầu.

### Telegram 429/timeout

- Tôn trọng `retry_after`; retry trong send deadline.
- Không commit state cho đến khi tất cả parts success.
- Partial delivery: đánh dấu `FAILED_TELEGRAM`, admin alert best-effort; batch kế tiếp so với state thành công cũ.

### Clock skew

- Không chạy batch nếu skew vượt tolerance được duyệt.
- Kiểm tra host NTP; không tự chỉnh giờ hệ thống từ process.

## 6. Admin alert policy

Alert chỉ cho technical failure, không dùng cho “không candidate”. Nội dung: service/version, `as_of`, category, endpoint ID, status/retry count, impact và next action. Không chứa token, chat ID, raw payload hay report content.

Cooldown đề xuất `ADMIN_ALERT_COOLDOWN_SECONDS=900` theo failure fingerprint; recovery alert gửi một lần khi dependency khỏe lại.

## 7. Dry-run 24 giờ

Pass criteria:

- Không overlap hoặc duplicate `as_of`.
- ≥99% eligible batches hoàn tất trong 60 giây.
- Không request-weight headroom breach/418.
- Memory không tăng không giới hạn; log rotation/retention hoạt động.
- Candidate count luôn 0–3; không gate bypass.
- Không secret/raw payload/report history bị lưu.
- Failure injection outcomes khớp partial-failure policy.

Artifact: tổng hợp metrics/counts và lỗi, không lưu toàn bộ report nghiệp vụ.

## 8. Pilot 3–7 ngày

- Chạy canary/test chat trước production chat.
- Reconcile ít nhất 30 snapshots cùng `as_of` với Binance.
- Đánh giá distribution của score, spread, candidate count và rejection reasons.
- Threshold chỉ đổi bằng config sau khi cập nhật/duyệt checklist; không đổi trọng số ngầm.
- Xác nhận Telegram readability, splitting và Futures link.

## 9. Release checklist

- Tài liệu/approval hiện hành; changelog Binance/Telegram đã review.
- Full test suite, secret/dependency/license scan pass.
- Contract/live smoke pass; request weights xác nhận lại.
- 24h soak và pilot evidence đạt.
- Config production reviewed bằng redacted diff.
- Token/chat ID được cấp qua secret channel; test rotation hoàn tất.
- Rollback artifact/version sẵn sàng.
- Một instance active; process supervisor và clock sync khỏe.

## 10. Rollback

Rollback bằng cách dừng scheduler, deploy version đã xác minh trước và khởi động lại với empty state. Candidate đầu sau rollback là `NEW×1`. Không cố khôi phục state từ log/report vì trái policy lưu trữ. Nếu lỗi do contract Binance thay đổi, giữ service tắt normal ranking cho đến khi catalog/fixtures/parser được cập nhật và duyệt.

## 11. Token rotation

1. Tạm dừng scheduler sau batch hiện tại.
2. Rotate/revoke token qua Telegram tooling chính thức.
3. Cập nhật secret store, không file/repo/chat.
4. Restart/preflight canary send.
5. Resume scheduler; kiểm tra log redaction.

## 12. Retention và cleanup

- Operational file logs: tối đa 10MB/file, ba backup, tối đa ba ngày; có thể tắt.
- Test/live reconciliation artifact: chỉ giữ đến khi release review hoàn tất rồi xóa theo quy trình dự án.
- Không archive raw Binance payload, Telegram message content, ranking/candidate history.
- Source-controlled synthetic/redacted fixtures được phép vì là test artifact nhỏ, không phải business history.

## 13. Definition of production-ready

- Mọi cổng Đợt 0–7 đạt và có evidence.
- Không quyết định mở ảnh hưởng correctness/safety.
- Public REST-only và endpoint allowlist được chứng minh.
- Runbook 429/418/outage/Telegram/rollback/token rotation đã diễn tập.
- Người dùng phê duyệt rõ việc bật Telegram production.
