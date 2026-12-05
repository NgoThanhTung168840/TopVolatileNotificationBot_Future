# Checklist duyệt trước khi viết code

> **Trạng thái: ĐÃ DUYỆT TOÀN BỘ ĐỢT 0**  
> Người duyệt: Chủ dự án  
> Ngày duyệt: 2026-12-03 (Asia/Bangkok)  
> Baseline tài liệu: `design-v1`

> **Phụ lục Rapid Move Alert: ĐÃ DUYỆT**
>
> Ngày cập nhật: 2026-12-04 (Asia/Bangkok)
>
> Người duyệt: Chủ dự án
>
> Baseline: `rapid-move-design-v1`

Không checkbox nào được xem là đã duyệt cho đến khi người dùng tự xác nhận. Chỉ bắt đầu Đợt 1 sau khi các mục bắt buộc được duyệt hoặc có quyết định thay thế được cập nhật đồng bộ vào cả ba tài liệu.

## 1. Phạm vi và an toàn

- [x] Repository/process/config/Telegram bot độc lập hoàn toàn với bot Spot; không sao chép code, config, secret hoặc Git history.
- [x] Universe chỉ `quoteAsset=USDT`, `contractType=PERPETUAL`, `status=TRADING`; loại USDC và delivery.
- [x] Chỉ public Binance USDⓈ-M market-data REST; không Binance API key, account/trading/order endpoint.
- [x] Không khuyến nghị LONG/SHORT, BUY/SELL; không đặt/sửa/hủy lệnh.
- [x] Không database hoặc lưu dài hạn candle, raw payload, candidate/report/ranking history.
- [x] State chỉ ở RAM và reset sau restart.

## 2. Thời gian và candle

- [x] `as_of = window_end`; window half-open `[window_start, window_end)`; candle phải `openTime < as_of`, `closeTime <= as_of-1ms`.
- [x] `REPORT_GRACE_SECONDS=10`; tính lõi UTC, hiển thị mặc định `Asia/Bangkok`.
- [x] Bắt buộc đúng 65 candle 1m liên tục: 60 baseline + 5 current; không current trong baseline, không nội suy gap.
- [x] Candle future/open/duplicate/missing hoặc hợp đồng mới thiếu history bị loại với reason rõ ràng.

## 3. Công thức và percentile

- [x] Swing 1m/5m/15m = `(max High - min Low) / min Low ×100`; không chia Open; Low phải >0.
- [x] Return 5m = `(Close cuối - Open đầu)/Open đầu ×100`; Swing không biểu diễn hướng.
- [x] Position 5m = `(Close cuối-Low 5m)/(High 5m-Low 5m)×100`; zero range invalid; Telegram ghi `Position 5m`.
- [x] RVOL/Activity dùng median của đúng 12 window 5m hoàn chỉnh trước; median phải >0.
- [x] Percentile = `100×(average_rank-1)/(N-1)`; N=1 → 50; ties average-rank; invalid không thành 0.
- [x] Swing/RVOL/Activity percentile tính trên toàn universe đủ điều kiện, giữ nguyên khi vào Top 20.
- [x] OI/Execution percentile tính trong nhóm candidate đủ enrichment.

## 4. Hard gates và selection

- [x] `MIN_24H_QUOTE_VOLUME=20000000` USDT.
- [x] `MIN_5M_QUOTE_VOLUME=100000` USDT.
- [x] `MIN_5M_TRADE_COUNT=200`.
- [x] `MAX_SPREAD_BPS=5` (0,05%), không phải 30 bps.
- [x] `MIN_CANDLE_COVERAGE=1.0`, `PRELIMINARY_TOP_N=20`, `TOP_N=3`.
- [x] `MIN_TOP_BOOK_NOTIONAL=0` mặc định tắt; chỉ bật gate sau pilot/phê duyệt.
- [x] `MIN_OPPORTUNITY_SCORE=60` chỉ là dry-run baseline và không thay thế liquidity/data-quality gates.
- [x] Top 20 = Top 15 Preliminary Score + Top 5 Swing 5m chưa trùng, tối đa 20.
- [x] Preliminary Score = 50% Universe Pctl Swing 5m + 30% Universe Pctl RVOL + 20% Universe Pctl Activity.
- [x] Tie-break selection: Swing 5m, Volume 5m giảm dần, symbol alphabet tăng dần.

## 5. Opportunity Score

- [x] Volatility = 20% Universe Pctl Swing 1m + 50% Swing 5m + 30% Swing 15m.
- [x] Relative Volume = Universe Pctl RVOL; Trade Activity = Universe Pctl Activity Ratio.
- [x] OI Activity = Enriched Pctl `abs(OI Change 5m)` nhưng Telegram giữ dấu.
- [x] Execution Quality = 70% Enriched Pctl `-Spread bps` + 30% Enriched Pctl `log10(1+Top-book Notional)`.
- [x] Opportunity Score giữ trọng số 40%/20%/15%/15%/10%.
- [x] Score là ranking tương đối, không phải xác suất thắng và không hoàn toàn so sánh tuyệt đối giữa các ngày.

## 6. OI và market snapshots

- [x] OI dùng `GET /futures/data/openInterestHist?period=5m`, field `sumOpenInterestValue`.
- [x] OI Change dùng đúng hai timestamp `as_of-5m` và `as_of`; `OI_STALE_TOLERANCE_SECONDS=90`.
- [x] Missing/stale/misaligned OI hoặc prior <=0 làm candidate bị loại; không chuyển thành 0/N/A trong normal candidate.
- [x] Top-book Notional = `min(bidPrice×bidQty, askPrice×askQty)`; bid/ask price/qty phải >0.
- [x] `MARKET_SNAPSHOT_MAX_AGE_SECONDS=15`; stale book/mark/index/funding làm candidate bị loại.
- [x] Spread là hard gate riêng, không chỉ là một phần Execution Quality.

## 7. State, context và Telegram

- [x] NEW/UP/DOWN/HOLD so với report gửi thành công trước; state chỉ commit sau successful send.
- [x] Streak đếm số report liên tiếp symbol xuất hiện Top 3, không đếm số lần cùng trạng thái.
- [x] Rời Top 3 thì xóa state; quay lại/restart là `NEW ×1`; Telegram fail không advance state.
- [x] Context có BTC/ETH Return/Swing/RVOL, tăng/giảm/đi ngang, median Swing universe và số RVOL >2x.
- [x] BTC/ETH lỗi hiển thị N/A và không làm hỏng report.
- [x] Candidate có Opportunity Rank/Score, Swing Rank, state/streak, mọi metric bắt buộc, data age và Binance Futures link.
- [x] Telegram tối đa 3 candidate; không ép đủ 3; 0 candidate gửi success heartbeat phân biệt technical failure.
- [x] HTML escape, message length, secret redaction và content scan cấm wording khuyến nghị lệnh.

## 8. REST strategy và vận hành

- [x] Dùng all-symbol ticker 24h, bookTicker và premiumIndex; không gọi bookTicker/premiumIndex riêng cho 20 symbol.
- [x] HTTP concurrency 8; kline batch size 25; request timeout 5s; whole-batch timeout 50s.
- [x] Retry tối đa 2 lần ngoài lần đầu; backoff 0.5s/1.0s + jitter 0–250ms; tôn trọng Retry-After.
- [x] 429 dừng request mới/backoff; 418 fail batch và admin alert cooldown, không retry dồn dập.
- [x] exchangeInfo TTL 6 giờ; runtime budget giữ ≥25% headroom; SLO ≥99% batch trong 60s.
- [x] Không overlap batch; một `as_of` tối đa một report.
- [x] Partial failure policy: exchangeInfo/ticker24h fail hoặc kline success <90% thì không gửi normal ranking.
- [x] Candidate enrichment stale/error bị loại; no-candidate hợp lệ gửi heartbeat; technical failure chỉ admin alert.

## 9. Log và retention

- [x] Chỉ operational log: error/retry/latency/request weight/health; không raw payload/report history.
- [x] `FILE_LOG_ENABLED=false`, `LOG_MAX_FILE_MB=10`, `LOG_BACKUP_COUNT=3`, `LOG_RETENTION_DAYS=3`.
- [x] Không log token, chat ID, URL có token hoặc secret; redaction bắt buộc.

## 10. Test và phát hành

- [x] Golden regression bắt buộc Swing chia Low và Position 5m.
- [x] Test N=1/N=2/ties/order/quiet/outlier; Top 15+5; 65 candle; half-open interval; OI alignment.
- [x] Test >500 symbol, all-symbol calls, request budget/retry, partial failure, overlap/duplicate as_of.
- [x] Test streak consecutive appearance, commit-on-success, Swing Rank/Futures link, market breadth và secret scan.
- [x] Soak dry-run 24 giờ; live reconciliation ít nhất 30 snapshots; pilot 3–7 ngày.
- [x] Production Telegram chỉ bật sau khi người dùng duyệt dry-run/pilot evidence.

## 11. Cổng cho phép viết code

- [x] Baseline runtime là Python 3.12+; package/version cụ thể chỉ pin ở Đợt 1 sau compatibility/security review.
- [x] Dùng Decimal cho price/volume/rate và chỉ dùng float có tolerance cho percentile nếu cần.
- [x] Một long-running process/một active instance; không multi-replica vì state/idempotency chỉ trong RAM.
- [x] Startup không backfill batch vừa qua; chờ mốc 5 phút kế tiếp để giảm duplicate sau restart.
- [x] Candidate enrichment lỗi bị loại và không backfill từ hạng 21 trong phiên bản đầu.
- [x] Telegram dùng `sendMessage` với HTML escaping; multi-part chỉ commit state khi mọi part thành công.
- [x] `ADMIN_ALERT_COOLDOWN_SECONDS=900` là baseline vận hành.
- [x] Người dùng xác nhận bộ tài liệu đã được duyệt và cho phép bắt đầu Đợt 1.

Duyệt tài liệu không tự động cho phép Telegram production; cổng đó chỉ mở sau Đợt 5/7.

## 12. Phụ lục duyệt Short-Term Persistent Trend Alert

> Checklist Rapid Move legacy bên dưới đã bị thay thế và chỉ còn giá trị truy vết. Checklist hiện hành:

- [x] Periodic Opportunity Report vẫn REST-first, chạy mỗi 5 phút và giữ nguyên công thức/ranking/state/output.
- [x] Không có `IMPULSE`, `EXTREME ±15%`, `CRITICAL ±20%` hoặc alert chỉ từ một nến.
- [x] Mục tiêu là xu hướng tăng/giảm tương đối đều trong khoảng ngắn; logic hai chiều đối xứng.
- [x] Nến 1m là dữ liệu chính; đánh giá cửa sổ trượt 5m/10m/15m; 15m không phải hard gate.
- [x] WebSocket phục vụ cập nhật/phát hiện sớm; REST xác minh candidate trước Telegram.
- [x] Score gồm slope/fit, efficiency, progressive closes, structure, volatility-normalized return, volume/activity và execution quality.
- [x] Single-candle dominance, spike hồi nhanh, structure break, spread/Last–Mark bất thường phải bị veto hoặc hạ điểm.
- [x] State machine là NEUTRAL/FORMING/CONFIRMED/ACCELERATING/WEAKENING/ENDED; FORMING không gửi Telegram.
- [x] Replay/calibration phải causal, không look-ahead và báo precision/recall/false-positive/detection delay.
- [x] Trend pipeline phải bounded và không ảnh hưởng periodic report.
- [ ] Technical design, API/fixture plan và migration plan mới đã được review nhất quán.
- [ ] Production thresholds đã được calibration và duyệt.
- [x] Metric target T0/T2 đã duyệt: precision tổng >=80%, từng chiều >=75%, spike rejection >=90%, P90 delay <=5 phút và target <=12 alerts/giờ.
- [x] T0-Contract đã duyệt: closed 1m confirmation, warm-up 75, windows 5/10/15, feature formulas và no production threshold trong T1.
- [x] T2 calibration dùng historical REST causal replay; T5 shadow vẫn dùng 6 giờ liên tục trên tối thiểu 20 symbol và là validation vận hành giới hạn.

Đặc tả hiện hành: [14-short-term-trend-business-requirements.md](14-short-term-trend-business-requirements.md).

### 12-L. Checklist Rapid Move legacy — KHÔNG CÒN HIỆU LỰC

- [x] Periodic Opportunity Report vẫn REST-first, chạy mỗi 5 phút và không đổi công thức/ranking/state hiện tại.
- [x] Rapid Move Alert là pipeline độc lập; lỗi/reconnect/alert storm không được ảnh hưởng periodic report.
- [x] Detection dùng public Binance WebSocket; REST chỉ xác minh pending event trước khi gửi.
- [x] Rolling window 60 giây theo event time, không theo ranh giới nến; reconnect phải warm-up lại đủ 60 giây.
- [x] EXTREME bắt đầu tại `abs(Return 60s) >=15%`; CRITICAL tại `>=20%`; logic tăng/giảm đối xứng.
- [x] Bắt buộc ba update liên tiếp cùng chiều vẫn đạt threshold để loại spike một tick.
- [x] REST verification bắt buộc universe, freshness, spread và Last/Mark consistency; lỗi verification fail-closed.
- [x] Cooldown cùng symbol/cùng chiều 300 giây; cho phép đúng một lần nâng cấp EXTREME→CRITICAL; reset dưới 7%.
- [x] Rapid state/ring buffer chỉ ở RAM, reset sau restart/reconnect; không backfill và không lưu tick/history dài hạn.
- [x] Alert Telegram chỉ mô tả TĂNG MẠNH/GIẢM MẠNH đã quan sát, không LONG/SHORT/BUY/SELL.
- [x] Alert storm có bounded queue/concurrency/rate limit và periodic report được ưu tiên request budget.
- [x] Test bắt buộc boundary hai chiều, rolling event-time, spike, stale/invalid, duplicate, cooldown, upgrade, reconnect và isolation.
- [x] WebSocket dùng routed market URL `wss://fstream.binance.com/market/ws/!miniTicker@arr`; field chuẩn là `E` event time, `s` symbol và `c` Last Price.
- [x] `RAPID_MOVE_MAX_LAST_MARK_DEVIATION_PERCENT=2`.
- [x] `RAPID_MOVE_MIN_TOP_BOOK_NOTIONAL=10000` USDT.
- [x] Verification concurrency 4, pending queue 100 và Telegram rapid-alert cap 6/phút.
- [x] Alert đầu tiên không chờ OI/Volume/RVOL/Trade Activity/Funding; chỉ dùng dữ liệu nhanh bắt buộc đã xác minh.

Phụ lục nghiệp vụ đã được duyệt. Bước tiếp theo được phép là cập nhật tài liệu kỹ thuật/API/fixture plan và kế hoạch triển khai chi tiết; chưa viết code Rapid Move Alert trước khi các tài liệu triển khai này hoàn tất và được review nhất quán.


