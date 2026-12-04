# Kế hoạch triển khai và kiểm thử theo từng đợt

> Bản kế hoạch thực thi có work package, test ID và cổng Go/No-Go nằm tại [08-implementation-wave-plan.md](08-implementation-wave-plan.md). Tài liệu này giữ vai trò roadmap cấp cao và ma trận requirement → test.

## 1. Nguyên tắc giao hàng

- Chưa viết source code trước khi Đợt 0 được người dùng duyệt bằng văn bản.
- Mỗi đợt phải có phạm vi, test bắt buộc, bằng chứng đầu ra, điều kiện hoàn tất và regression chạy lại.
- Unit/golden/property test dùng fixture bất biến; live test chỉ xác nhận tích hợp.
- Không kết nối Telegram production trước cổng duyệt Đợt 5/7.
- Mọi thay đổi universe, công thức, gate, threshold, state hoặc disclaimer phải cập nhật đặc tả và golden tests trước implementation.
- Rapid Move Alert là workstream mới, không được chèn ngầm vào pipeline báo cáo 5 phút. Chưa viết code cho workstream này trước khi phụ lục duyệt và tài liệu kỹ thuật/API/fixture được chốt.

## 1.1. Workstream bổ sung — Short-Term Persistent Trend Alert

> Kế hoạch Rapid Move R0–R4 bên dưới đã hoàn tất về mặt code legacy nhưng không còn phù hợp với nghiệp vụ mới. Phương án thay thế và migration nằm tại [15-short-term-trend-implementation-proposal.md](15-short-term-trend-implementation-proposal.md). Không bật production behavior legacy.

Workstream này được triển khai sau baseline Đợt 1–8 và có cổng Go/No-Go riêng:

1. `R0 — Business approval`: duyệt rolling 60s, threshold 15%/20%, confirmation, cooldown/reset và các quyết định còn mở.
2. `R1 — API/technical contract`: chốt Binance WebSocket stream, event schema/time, reconnect, REST verification, resource isolation và security.
3. `R2 — Detection engine`: ring buffer/event-time, symmetric thresholds, confirmation và deterministic state machine.
4. `R3 — Verification/output`: REST gates, Telegram renderer/sender, cooldown/upgrade và failure isolation.
5. `R4 — Fault/load/pilot`: disconnect/reconnect, alert storm, weight competition, soak, live reconciliation và production approval.

Mỗi đợt phải có unit/contract/golden/fault tests; regression luôn chạy lại toàn bộ Periodic Opportunity Report để chứng minh không thay đổi hành vi hiện tại.

## 2. Đợt 0 — Chốt đặc tả và baseline

**Phạm vi**

- Duyệt ba tài liệu, công thức, gates, default config, Telegram format, request budget và partial-failure policy.
- Xác nhận repository/remote/dependency độc lập, không mang code/config/secret/history từ bot Spot.

**Test bắt buộc**

- Walkthrough tối thiểu hai fixture tính tay: một candidate đạt và một symbol bị gate loại.
- Review ma trận requirement → công thức/source → test ID.
- Đối chiếu endpoint, field và weight với tài liệu Binance USDⓈ-M hiện hành.

**Bằng chứng đầu ra**

- Biên bản quyết định/checklist do người dùng duyệt; bảng request budget có ngày xác minh.

**Hoàn tất khi**

- Không còn quyết định mở ảnh hưởng score, selection, output hoặc vận hành.

**Regression chạy lại**

- Markdown link check, terminology/formula cross-check và forbidden-pattern scan toàn `docs/`.

## 3. Đợt 1 — Khung dự án độc lập

**Phạm vi**

- Tạo package/config/domain model/scheduler abstraction; lint, type check, test runner và CI.
- Secret chỉ dành cho Telegram; public Binance REST không có API key.

**Test bắt buộc**

- Config validation cho mọi default trong approval checklist.
- Static allowlist chỉ public market-data endpoints; không order/account endpoint.
- Secret scanning; `.env`, token và chat ID không được Git/log theo dõi.
- Dependency/import scan chứng minh không phụ thuộc bot Spot.

**Bằng chứng đầu ra**

- CI report lint/type/unit/secret scan; dependency manifest và endpoint allowlist.

**Hoàn tất khi**

- Pipeline pass; skeleton start/stop an toàn, chưa gọi Telegram production.

**Regression chạy lại**

- Toàn bộ Đợt 0 + config/static/security tests.

## 4. Đợt 2 — REST collection và chuẩn hóa thời gian

**Phạm vi**

- Client cho time, exchangeInfo, ticker 24h, kline 1m, all-symbol bookTicker/premiumIndex và OI history.
- TTL cache, concurrency 8, kline batch size 25, timeout/retry/backoff/rate-limit budget.
- Half-open interval, 65 candle liên tục và data freshness/alignment.

**Test bắt buộc**

- Contract fixture cho field Binance, gồm `quoteVolume`, `sumOpenInterestValue`, timestamp và numeric string.
- Universe loại USDC, delivery và non-TRADING.
- `as_of` boundary `04:59.999/05:00.000`, qua giờ/ngày, clock skew, future/open candle, duplicate openTime, missing minute.
- Đủ đúng 65 candle; current 5 candle không lọt vào 60-candle baseline; contract mới thiếu lịch sử bị loại có reason.
- OI: đúng hai kỳ, thiếu đầu/cuối, stale, prior=0, response đảo thứ tự và duplicate timestamp.
- Snapshot invalid/stale; bid/ask price/qty <=0; ask < bid.
- 429/418/Retry-After, timeout, 5xx, malformed JSON; retry budget chung.
- Load fixture hơn 500 symbol; xác nhận kline weight `1/symbol` với limit 65.
- Xác nhận ticker 24h/bookTicker/premiumIndex dùng all-symbol call, không N calls.

**Bằng chứng đầu ra**

- Contract-test report; timeline fixture; runtime weight capture và budget report cho 500/600 symbol.

**Hoàn tất khi**

- Snapshot đồng nhất theo `as_of`, không candle mở/tương lai và projected weight còn ≥25% headroom.

**Regression chạy lại**

- Đợt 1 + toàn bộ contract/time/rate-limit tests.

## 5. Đợt 3 — Metrics, hard gates và Top 20

**Phạm vi**

- Swing/Return/Position 5m/Volume/RVOL/Trade/Activity và market breadth.
- Hard gates 24h/5m/trades/candle; universe percentile; Top 15 composite + Top 5 Swing.

**Test bắt buộc**

- Golden test bắt buộc chứng minh Swing chia `min Low`, không chia Open; fixture có Open khác Low để chống regression.
- Position 5m trong `[0,100]`; High=Low invalid, không đổi thành 0; Telegram label sau này phải là `Position 5m`.
- Baseline median 12 previous windows; median 0/thiếu current/missing candle đều bị loại.
- Gates đúng `20M/100K/200/coverage=1.0`; boundary ngay dưới/bằng/trên ngưỡng.
- Percentile chính xác với N=1, N=2, tất cả bằng nhau, nhiều ties, input đảo thứ tự, quiet batch và một outlier lớn.
- Candle percentiles tính trên toàn universe đủ điều kiện và giữ nguyên khi vào Top 20.
- Acceptance test Top 15 composite + 5 symbol Swing chưa trùng; trường hợp Swing outlier không thuộc Top 15 vẫn được chọn.
- Deterministic tie-break Swing/Volume/symbol và Swing Rank.
- Market breadth: tăng/giảm/đi ngang, median Swing, RVOL >2x; BTC/ETH N/A không làm batch fail.

**Bằng chứng đầu ra**

- Bảng tính tay/golden outputs; percentile property report; candidate-selection trace.

**Hoàn tất khi**

- Metrics tái lập được; output enrichment ≤20; không symbol trượt hard gate đi tiếp.

**Regression chạy lại**

- Đợt 2 + toàn bộ metrics/gates/percentile/selection tests.

## 6. Đợt 4 — Enrichment và Opportunity Score

**Phạm vi**

- Spread, bid/ask/top-book notional, OI, funding, basis, mark; enriched percentiles; Opportunity Score; Top 3.

**Test bắt buộc**

- Top-book formulas: bid price×qty, ask price×qty, min hai phía; xác nhận đây không phải full depth.
- Spread hard gate ≤5 bps độc lập với Execution Quality; score cao không vượt gate.
- OI Activity dùng `abs(OI Change)` nhưng presentation giữ dấu.
- Enriched percentile chỉ trong candidate đủ enrichment; missing/stale không biến thành 0.
- Golden test đúng component `20/50/30`, final weights `40/20/15/15/10`, precision-before-rounding.
- Qualification cho 0/1/2/3/>3; tie-break final deterministic; `MIN_OPPORTUNITY_SCORE=60` chỉ dry-run gate.
- Score explanation test xác nhận không mô tả score như xác suất thắng.

**Bằng chứng đầu ra**

- Score trace raw → percentile → component → final; gate/rejection report.

**Hoàn tất khi**

- Mọi final candidate có đủ field bắt buộc, qua tất cả gate và giải thích được score.

**Regression chạy lại**

- Đợt 3 + enrichment/OI/score/gate tests.

## 7. Đợt 5 — State machine và Telegram

**Phạm vi**

- NEW/UP/DOWN/HOLD, streak consecutive appearances, commit-on-success; HTML renderer; heartbeat/admin alert; dry-run.

**Test bắt buộc**

- Transition: `#3 NEW×1 → #2 UP×2 → #1 UP×3 → #1 HOLD×4`; DOWN, rời/quay lại, restart.
- Telegram failure/retry không advance state; chỉ successful send commit rank/streak.
- Snapshot 0/1/2/3 candidate và missing optional context.
- Candidate bắt buộc có Swing Rank, `Position 5m`, top-book notional, data age và đúng Binance Futures link.
- HTML escaping, Unicode, message length/splitting; link symbol allowlist.
- Content scan cấm “LONG NOW”, “SHORT NOW”, “BUY”, “SELL” và wording khuyến nghị lệnh.
- Heartbeat success-no-candidate khác technical failure; admin alert có cooldown.
- Token/chat ID/URL token không xuất hiện trong output/log.

**Bằng chứng đầu ra**

- Transition table report; Telegram snapshots đã redacted; send-failure trace.

**Hoàn tất khi**

- Người dùng duyệt dry-run format; state đúng qua toàn chuỗi fixture.

**Regression chạy lại**

- Đợt 4 + state/renderer/content/security tests.

## 8. Đợt 6 — Scheduler, partial failure và vận hành

**Phạm vi**

- Trigger grace 10s; no-overlap/idempotency `as_of`; whole-batch timeout 50s; logging/rotation/health; runbook.

**Test bắt buộc**

- Concurrent trigger/batch overlap và duplicate `as_of`: tối đa một report.
- Partial failures: exchangeInfo/ticker24h fail; kline success dưới/trên 90%; one-symbol fail; BTC/ETH fail; enrichment stale; Telegram fail.
- Không gửi normal report khi dữ liệu diện rộng thiếu; no-candidate hợp lệ vẫn heartbeat.
- Log rotation 10MB×3, retention 3 ngày, file logging off, redaction và health counters.
- SLO load test ≥500 symbol; ≥99% batch dưới 60s; request budget normal/worst/retry.
- Soak dry-run 24 giờ: memory ổn định, không duplicate, không state advance sai, không retention vượt policy.

**Bằng chứng đầu ra**

- Fault matrix report, SLO/weight dashboard snapshot, 24h soak report và runbook rehearsal record.

**Hoàn tất khi**

- Mọi failure có outcome đúng policy; không duplicate; memory/log/weight nằm trong giới hạn.

**Regression chạy lại**

- Full suite Đợt 1–5 + fault/load/soak tests.

## 9. Đợt 7 — Pilot và production

**Phạm vi**

- Shadow/dry-run 3–7 ngày; đo score/spread/gate/frequency 0–3; hiệu chỉnh config có phê duyệt; canary Telegram rồi rollout.

**Test bắt buộc**

- Live reconciliation ít nhất 30 snapshots với Binance cùng `as_of`.
- Không symbol ngoài universe, candle mở, gate bypass, >3 candidate hoặc duplicate report.
- Xác nhận ≥99% batch trong 60s; kiểm tra request-weight headers và headroom.
- Diễn tập 429, 418, Binance/Telegram outage, token rotation và rollback.

**Bằng chứng đầu ra**

- Pilot report 3–7 ngày, 30-snapshot reconciliation sheet, approved thresholds và release checklist.

**Hoàn tất khi**

- Người dùng duyệt format/threshold/pilot evidence; production bật bằng config, không sửa logic tại chỗ.

**Regression chạy lại**

- Full CI + live smoke + canary + release security scan.

## 10. Ma trận requirement → test

| Requirement | Test chính | Đợt |
|---|---|---:|
| Universe USDT PERPETUAL TRADING | Universe contract/filter tests | 2 |
| 65 candle, half-open `as_of` | Timeline/boundary/gap tests | 2 |
| Swing chia Low | Golden fixture Open ≠ Low | 3 |
| Position 5m | Formula/bounds/zero-range | 3 |
| Hard liquidity gates | Boundary gate matrix | 3/4 |
| Top 15 composite + Top 5 Swing | Selection acceptance/outlier | 3 |
| Universe percentile | N=1/N=2/ties/order/outlier | 3 |
| OI timestamp alignment | Two-period OI fault matrix | 2/4 |
| Top-book/spread | Formula/freshness/gate tests | 4 |
| Opportunity weights | Golden score trace | 4 |
| Output 0–3 | Qualification/snapshot tests | 4/5 |
| Streak consecutive appearance | Transition table | 5 |
| Commit-on-success | Telegram failure state test | 5 |
| Swing Rank + Futures link | Renderer snapshots/link validation | 5 |
| Market breadth | Breadth/context N/A tests | 3/5 |
| Request budget >500 symbols | Load/weight/retry tests | 2/6 |
| Partial-universe failure | Fault policy matrix | 6 |
| No overlap/duplicate `as_of` | Concurrency/idempotency | 6 |
| No secret/API key/order endpoint | Secret/static allowlist scans | 1–7 |
| Live correctness | ≥30 snapshot reconciliation | 7 |
| Stability | 24h soak + 3–7 day pilot | 6/7 |

## 11. Test matrix theo lớp

| Lớp | Mục tiêu | Tần suất |
|---|---|---|
| Unit | Formula, gate, validation, state | Mỗi commit |
| Property | Percentile/range/order invariants | CI |
| Golden/snapshot | Score, selection, Telegram format | CI |
| Contract fixture | Binance payload/field compatibility | CI |
| Static/security | Endpoint allowlist, secret, dependency | CI và release |
| Fault simulation | 429/418/timeout/partial failure | Mỗi release |
| Load/soak | >500 symbols, budget, 24h stability | Trước production |
| Live reconciliation | Dữ liệu public thật, ≥30 snapshots | Pilot |
| Canary | Telegram và vận hành thật | Trước rollout |
