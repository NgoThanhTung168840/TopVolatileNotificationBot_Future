# T4 — Runtime integration status

## Outcome

T4 provides an executable, dependency-injected runtime boundary for closed Binance
USDⓈ-M `@kline_1m` events. It keeps exactly 75 contiguous closed candles per symbol,
invalidates all volatile input on WebSocket generation changes, advances the T3
lifecycle, and sends only after T3 REST re-verification.

The scheduled 5-minute report retains absolute REST priority through the shared
resource arbiter. Trend workers are bounded to four, their queue to 100, and service
shutdown cancels and joins them within the supplied deadline. Disabled mode is
observationally inert; shadow mode evolves lifecycle state without REST or Telegram.

## Production gate

Chủ dự án đã duyệt ngày 2026-12-06 cho phép dùng bộ owner-reference v2 làm acceptance
baseline ban đầu và bổ sung regression case trong quá trình vận hành. Artifact
`config/trend-production-policy-v2.json` vì vậy là **owner-baseline GO**, không phải tuyên bố
đã đạt precision/recall thống kê trên corpus lớn. Artifact chứa đầy đủ detector, lifecycle,
execution gates, approval basis và được xác thực bằng SHA-256 trước khi composition.

`compose_service` hiện tự dựng evaluator, REST verifier, lifecycle, Telegram delivery và bộ quét
REST-first sau mỗi nến 1 phút đóng. Bộ quét warm-up 75 nến, chỉ dùng hợp đồng USDT perpetual
`TRADING`, dùng `PRICE_FILTER.tickSize`, chia sẻ resource arbiter với báo cáo 5 phút và nhường
tài nguyên khi periodic batch chạy. Artifact sai hash/schema/decision, thiếu Telegram delivery
hoặc cấu hình không khớp đều fail closed.

Owner-reference v2 có bốn case hợp lệ dùng làm timing baseline với tolerance vận hành ±5 phút.
Case `OWNER-ZEREBRO-DOWN-02` được giữ làm known data conflict: giá đóng trong interval tăng thay
vì giảm nên không được dùng để ép detector phát DOWN. Calibration T2 cũ vẫn là NO_GO cho mọi
tuyên bố metric thống kê; owner-baseline GO chỉ cho phép vận hành có giới hạn và thu regression.

Dependency injection vẫn được giữ cho test, nhưng production mặc định chỉ nhận evaluator được dựng
từ artifact đã xác thực.

### Strong-move-only v2

Theo phản hồi vận hành ngày 2026-12-06, relative-volatility score đơn thuần quá nhạy trong regime
MAD thấp. Policy v2 thêm hard gate Return tuyệt đối 5m/10m/15m tương ứng 2%/3.5%/5%, bắt buộc cả
ba cửa sổ cùng chiều. Pullback vẫn được chấp nhận khi không vượt 45% biên độ ròng; single-candle
contribution tối đa 75%. Gate tuyệt đối chạy trước score tương đối nên biến động nhỏ không thể đạt
trend chỉ vì baseline volatility thấp.

## Executable checks

- strict closed-1m parser and malformed/open-frame rejection;
- exact 75-candle warm-up and generation reset;
- disabled equivalence and shadow no-send behavior;
- lifecycle evaluation after warm-up;
- periodic priority over bounded background verification;
- bounded start/shutdown health state;
- all T1–T4, Rapid and periodic regression tests remain required before release.
