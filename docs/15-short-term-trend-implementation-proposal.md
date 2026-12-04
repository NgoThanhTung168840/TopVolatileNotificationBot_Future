# Đề xuất triển khai Short-Term Persistent Trend Alert

Trạng thái: **ĐỀ XUẤT — CẦN DUYỆT TRƯỚC KHI SỬA CODE**  
Nguồn nghiệp vụ: [14-short-term-trend-business-requirements.md](14-short-term-trend-business-requirements.md)

## 1. Chiến lược migration

Code Rapid Move hiện có được xem là legacy. Không sửa trực tiếp threshold 15/20 thành số thấp hơn vì detector 60 giây, state EXTREME/CRITICAL và renderer cũ không biểu diễn đúng nghiệp vụ mới.

Phương án an toàn:

1. Giữ `Periodic Opportunity Report` nguyên trạng.
2. Giữ feature legacy luôn disabled trong quá trình migration.
3. Tái sử dụng có chọn lọc WebSocket lifecycle, bounded queue, REST arbiter, Telegram serialization và resilience đã được kiểm thử.
4. Xây domain/detector/state/renderer mới cho short-term trend.
5. Chỉ xóa hoặc archive legacy sau khi parity, regression và pilot đạt cổng Go.

## 2. Đợt T0 — Contract, dataset và calibration protocol

**Tiến độ:** **COMPLETE/GO.** T0-Contract, metric targets và T0-Evidence đã đạt. Final evidence có 601 mẫu/43 symbol, kappa 0.8199, đủ minimum hai reviewer, không overlap/purge/hash error; continuous corpus và owner-reference audit đều đạt. T1 được phép bắt đầu.

**Phạm vi**

- Chốt event/candle contract, clock, missing-minute, open-candle policy và warm-up.
- Chốt công thức chính xác cho slope normalization, `R²`, ATR/volatility baseline, efficiency, structure, pullback và single-candle contribution.
- Xây taxonomy gán nhãn: `UP`, `DOWN`, `NO_TREND`, `SPIKE_REVERSAL`, `CHOP`, `INSUFFICIENT`.
- Chốt horizon phát hiện và quy tắc timestamp của ground truth để tránh look-ahead.
- Thu tập replay đại diện: smooth trend, accelerating trend, pullback hợp lệ, liquidation spike, thin-book move, ranging/chop và missing data.

**Kiểm thử/cổng**

- Contract tests cho closed/open candle, duplicate, gap, out-of-order và future timestamp.
- Unit tests tính tay cho mọi feature ở cả hai chiều.
- Metamorphic test: đảo dấu return phải đổi UP↔DOWN nhưng giữ magnitude/score tương ứng.
- Dataset checksum, provenance và split train/calibration/holdout không chồng thời gian.
- Go khi công thức không còn quyết định mở và fixture có review nghiệp vụ.

## 3. Đợt T1 — Pure feature engine

**Phạm vi**

- Ring/candle windows 5m/10m/15m.
- Regression slope/fit, efficiency, progressive closes, market structure, pullback, volatility-normalized return và single-candle dominance.
- Pure immutable evaluation, không network, không Telegram, không state commit.

**Kiểm thử/cổng**

- Unit/boundary/property tests cho từng feature.
- Golden vectors được tính độc lập bằng spreadsheet/reference implementation.
- Zero division, flat price, extreme decimal, new listing và missing window fail-safe.
- Benchmark toàn universe ở nhịp 1 giây; CPU/memory bounded.
- Go khi golden/property tests đạt và sai số số học nằm trong tolerance đã duyệt.

## 4. Đợt T2 — Score, veto và calibration

**Phạm vi**

- Implement score trọng số 25/20/15/15/10/10/5.
- Implement veto: spike/reversal, single-candle dominance, structure break và execution anomaly.
- Chạy calibration offline; không tự tối ưu trên holdout.
- Chọn threshold confirmation, consecutive evaluations, weakening/ended và cooldown.

**Kiểm thử/cổng**

- Replay causal từng timestamp, không dùng candle tương lai.
- Báo confusion matrix riêng UP/DOWN và từng nhóm volatility/liquidity.
- Báo precision, recall, false-positive rate, median/P90 detection delay.
- Kiểm tra độ nhạy khi threshold thay đổi và stability giữa calibration/holdout.
- Go chỉ khi chủ dự án duyệt metric target và production constants; nếu chưa đạt phải quay lại feature/label, không hạ gate tùy tiện.

## 5. Đợt T3 — State machine và notification

**Phạm vi**

- `NEUTRAL → FORMING → CONFIRMED → ACCELERATING → WEAKENING → ENDED`.
- Confirmation nhiều lần đánh giá, dedup, lifecycle cooldown/re-arm và opposite-direction transition.
- REST verification snapshot nhất quán.
- Renderer Telegram mới; `ACCELERATING` update mặc định off.

**Kiểm thử/cổng**

- Transition-table tests đầy đủ cho UP/DOWN.
- Một nến ngược không đảo trend; structure break kết thúc deterministic.
- Send failure/ambiguous response không commit sai state.
- Golden Telegram snapshots, escaping, length và neutral wording.
- Queue/concurrency/rate-limit tests; REST timeout/429/418 fail-closed.
- Go khi không duplicate, không alert FORMING và hai chiều đối xứng.

## 6. Đợt T4 — Production integration và isolation

**Phạm vi**

- Nối WebSocket ingestion vào feature engine mới.
- Tái sử dụng request arbiter và serialized Telegram sender.
- Feature flags riêng: legacy luôn off; trend detector shadow-mode mặc định.
- Health/admin counters mới không chứa raw history.

**Kiểm thử/cổng**

- Disconnect/reconnect/stale stream/gap/warm-up.
- Alert storm, bounded queue, worker cancellation và shutdown.
- Chạy periodic pipeline đồng thời dưới REST/Telegram fault injection.
- So sánh periodic control với joint run: schedule, score, Top 3, state và output phải giống nhau.
- Full regression, type/lint/security/build/supply-chain gates.
- Go khi isolation được chứng minh và không còn reference runtime tới threshold legacy.

## 7. Đợt T5 — Shadow, pilot và production gate

**Phạm vi**

- Shadow mode không Telegram production; ghi metric tổng hợp ngắn hạn theo retention policy.
- Reconcile live candle/REST contract và sample thủ công các candidate/confusion cases.
- Canary test chat, sau đó pilot giới hạn nếu được duyệt.

**Kiểm thử/cổng**

- Tối thiểu 6 giờ shadow liên tục; đây là validation giới hạn và không đại diện nhiều market regime.
- Review mẫu UP, DOWN, false positive, missed trend và spike rejection.
- So sánh metric live với holdout; kiểm tra drift theo liquidity/volatility bucket.
- Diễn tập rollback, WebSocket outage, REST throttling và Telegram ambiguity.
- Production chỉ Go khi threshold, precision target, alert volume, runbook và owner approval đều hoàn tất.

## 8. Thứ tự ưu tiên và nguyên tắc dừng

- T0/T1 có thể bắt đầu sau khi tài liệu kỹ thuật/API/fixture mới được duyệt.
- T2 là cổng nghiệp vụ quan trọng nhất; chưa đạt calibration thì không nối Telegram.
- T3/T4 không được dùng threshold “tạm” làm production default.
- T5 không được ghi PASS bằng fixture/replay; bằng chứng live phải là live thật.
- Bất kỳ regression nào của báo cáo 5 phút là P0 và chặn merge/release.

## 9. Đầu ra cần tạo trước coding

1. Technical design thay thế `docs/10-rapid-move-technical-design.md`.
2. API/data contract và fixture catalog thay thế `docs/11-rapid-move-api-and-fixture-plan.md`.
3. Test matrix requirement → test ID cho T0–T5.
4. Migration map: thành phần legacy nào reuse, replace, archive.
5. Calibration protocol và metric targets được chủ dự án duyệt.
