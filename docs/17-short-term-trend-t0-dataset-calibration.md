# T0 — Dataset, labeling và calibration protocol

Trạng thái: **T0-EVIDENCE COMPLETE — GO CHO T1**

## 1. Mục tiêu

Tạo bằng chứng có thể lặp lại để chọn threshold mà không look-ahead, không overfit một symbol hoặc một giai đoạn pump, và đo đúng trade-off giữa phát hiện sớm với cảnh báo sai.

## 2. Taxonomy nhãn

| Label | Định nghĩa review |
|---|---|
| `UP` | chuyển động tăng phân bố qua nhiều nến, cấu trúc tiến triển và tồn tại tối thiểu 5 phút |
| `DOWN` | đối xứng với UP |
| `NO_TREND` | không có hướng bền đủ điều kiện |
| `SPIKE_REVERSAL` | một/few candle chi phối rồi hồi hoặc phá cấu trúc trong horizon review |
| `CHOP` | net move có thể lớn nhưng path nhiễu, đổi hướng nhiều, efficiency thấp |
| `INSUFFICIENT` | gap, listing mới, schema/freshness hoặc baseline không đủ |

Mỗi interval có `onset_time`, `confirmable_time`, `end_time`, label, confidence, reviewer và reason. `confirmable_time` là timestamp sớm nhất reviewer cho rằng bằng chứng quá khứ đã đủ; không phải timestamp đạt cực trị tương lai.

## 3. Thu thập và retention

- Chỉ public USDⓈ-M market data, không API key.
- Mỗi sample giữ tối thiểu 75 nến pre-roll, interval được gán nhãn và tối đa 30 nến post-roll để review kết thúc; post-roll bị che khỏi detector replay.
- Lưu fixture đã chọn, nhỏ, immutable trong Git; raw capture lớn nằm ngoài Git và bị xóa theo retention sau khi trích sample/checksum.
- Manifest bắt buộc: symbol, UTC interval, source endpoint, request params redacted, capture time, SHA-256, synthetic/live, schema version và license/provenance note.
- Không dùng ảnh chart làm input số học; ảnh chỉ hỗ trợ thảo luận. Sample phải có OHLCV/trade count machine-readable.

## 4. Sampling

Tập tối thiểu trước calibration:

- Ít nhất 40 interval mỗi lớp UP, DOWN, SPIKE_REVERSAL và CHOP.
- Ít nhất 80 NO_TREND; ít nhất 20 INSUFFICIENT contract cases.
- Ít nhất 20 symbol; không symbol nào chiếm quá 15% sample có nhãn.
- Có bucket thanh khoản cao/trung bình/thấp và volatility cao/trung bình/thấp.
- Có nhiều ngày/phiên; không lấy các cửa sổ overlap gần nhau làm sample độc lập.

Đây là minimum dataset gate, không phải cam kết đủ statistical power. Báo confidence interval khi sample nhỏ.

## 5. Label review

- Hai reviewer độc lập gán toàn bộ cùng dataset ở cả sáu lớp trước adjudication; không chỉ positive/spike.
- Reviewer xác định `confirmable_time` bằng progressive reveal từng nến. Không được xem phần tương lai rồi ước lượng ngược timestamp.
- Không cho reviewer biết score/threshold của detector ở vòng label đầu.
- Báo unweighted multiclass Cohen's kappa trước adjudication, raw agreement và per-class agreement. Kappa <0.70 chặn calibration và yêu cầu sửa guideline/re-label blind. Nhãn confidence LOW vẫn tham gia kappa nhưng phải báo sensitivity khi loại LOW.

### 5.1. Labeling guideline v2

Áp dụng theo thứ tự ưu tiên; reviewer dùng progressive reveal và không xem mining stratum:

1. `INSUFFICIENT`: có gap/duplicate/invalid OHLC hoặc không đủ 75 pre-roll; dừng phân loại.
2. `SPIKE_REVERSAL`: có directional step lớn tối thiểu 4 lần robust 1m sigma, step đó chiếm ít nhất 60% peak excursion, sau đó giá hồi tối thiểu 50% peak excursion trước cuối interval và không tái lập cấu trúc cùng hướng. Nến lớn nhưng **không hồi đủ** không được gọi spike reversal.
3. `UP/DOWN`: tại prefix sớm nhất từ 5 nến trở lên, standardized net move >=3, efficiency >=0.55, progressive-close ratio >=0.60, R² >=0.65, structure >=0.55 và không thỏa spike-reversal. Trend được giữ nếu một pullback nhỏ không phá cấu trúc.
4. `CHOP`: range/path material (standardized excursion >=3) nhưng không đạt trend; efficiency <0.45 hoặc có ít nhất 40% bước đổi dấu, và không thỏa spike-reversal.
5. `NO_TREND`: mọi trường hợp hợp lệ còn lại, gồm chuyển động không đủ material hoặc không đủ persistence.

`robust 1m sigma` dùng đúng 59 return từ 60 pre-roll candles theo data contract. Các boundary bằng ngưỡng được tính là đạt. Confidence HIGH khi vượt mọi boundary ít nhất 20%, MEDIUM khi đạt nhưng nằm trong 20% boundary, LOW khi classification phụ thuộc một boundary duy nhất. Reviewer phải ghi raw metric tại `confirmable_time` trong reason để review có thể tái lập.

Clarification `SPIKE_REVERSAL` SR-1..SR-7 ngày 2026-12-06:

- Xét mọi candidate step `>=4σ`, không chỉ nến lớn nhất; tie-break theo contribution giảm dần rồi
  open time tăng dần.
- Candidate phải đồng thời chiếm `>=60%` peak excursion và `>=60%` toàn close-range của interval.
- Recovery được cap trong `[0,1]`; cả first recovery và final close phải giữ recovery `>=50%`.
- Loại spike nếu sau recovery xuất hiện close extreme mới cùng hướng hoặc một qualifying trend prefix
  cùng hướng dài ít nhất 5 nến.
- Confidence không được thay đổi boolean eligibility. Local counter-step trong một trend lớn không phải
  `SPIKE_REVERSAL` nếu không đạt full-interval dominance.

Vòng review đầu ngày 2026-12-05 đạt kappa `0.511182`, không đạt. Kết quả này bị loại khỏi acceptance; guideline v2 được phát hành trước blind relabel vòng hai, không adjudicate vòng một để nâng kappa.

## 6. Split chống leakage

- Split theo block thời gian, không random từng candle.
- `calibration`: 60%; `validation`: 20%; `holdout`: 20%.
- Purge ít nhất 90 phút giữa các split và group cùng symbol/day để tránh overlap leakage.
- Holdout niêm phong: chỉ chạy sau khi mapping/threshold/version đã freeze; không tune lại trên holdout.
- Giữ thêm continuous corpus nguyên vẹn, không tham gia mining/chọn candidate/gán threshold, chỉ mở sau freeze để đo prevalence và alerts/giờ trên dòng thời gian liên tục.
- Dataset/version mới nếu thay label, feature formula hoặc split.

## 7. Replay protocol

1. Feed candle theo open/close time tăng dần.
2. Tại mỗi closed minute, tạo evaluation chỉ từ dữ liệu đã feed.
3. Không expose post-roll, label hoặc future REST snapshot cho detector.
4. Ghi state transition, raw features, mapped components, score, veto/reason và evaluation latency.
5. Một alert đúng khi direction đúng và confirmation nằm trong labeled interval từ `confirmable_time` đến `end_time`.
6. Alert ở NO_TREND/SPIKE_REVERSAL/CHOP là false positive; missed UP/DOWN là false negative.
7. Detection delay = `alert_time-confirmable_time`; alert trước confirmable_time được review riêng, không tự coi là tốt hơn.

## 7.1. Continuous untouched corpus

Dataset case-control 260 interval dùng calibration/classification nhưng không được dùng để tuyên bố precision theo prevalence hoặc alerts/hour. Phải có thêm corpus liên tục, untouched:

- Tối thiểu 20 symbol × 24 giờ liên tục, không chọn trước theo biến động.
- Tách ngày/symbol-time khỏi calibration, validation, holdout và owner references.
- Feed toàn bộ minute theo causal replay; mọi alert được review, kể cả khoảng không có candidate đã chọn trước.
- Corpus này là nguồn đo alerts/hour, symbol concentration và precision theo prevalence thực nghiệm.
- Không tune threshold trên corpus; chỉ đánh giá một lần sau freeze như operational holdout.

## 8. Metrics bắt buộc

- Confusion matrix theo UP/DOWN và negative subtype.
- Precision, recall, false-positive rate, F1.
- Median/P90 detection delay và tỷ lệ alert trước 25%/50% duration của trend.
- Alerts/symbol/day và global alerts/hour.
- Spike rejection rate.
- Metric theo liquidity bucket, volatility bucket và symbol concentration.
- Bootstrap 95% confidence interval theo interval, không theo từng candle.

## 9. Threshold selection

- Tối ưu lexicographic: đạt precision floor trước, sau đó giảm P90 delay, sau đó tăng recall.
- Không chọn threshold chỉ vì F1 cao nếu alert volume vượt operational cap.
- Calibration sinh empirical-CDF mapping; validation chọn candidate threshold; holdout chỉ đánh giá một lần cho mỗi version.
- Mọi threshold table phải kèm dataset version, commit, metric và sensitivity ±5 score points.
- Nếu UP/DOWN chênh lệch lớn, điều tra data bias trước; không mặc định dùng threshold bất đối xứng.

## 10. Metric target đã được chủ dự án duyệt

Chủ dự án duyệt ngày 2026-12-04 (Asia/Bangkok). Đây là acceptance target, chưa phải kết quả đo:

- Precision tổng >=80%.
- Precision riêng UP và DOWN >=75%.
- Spike rejection >=90%.
- P90 detection delay <=5 phút tính từ `confirmable_time`.
- Không quá 6 trend alerts/phút toàn bot và target vận hành <=12 alerts/giờ trong điều kiện bình thường.
- Periodic report regression: zero behavioral difference.

Nếu dataset không chứng minh được target, T2 là NO-GO; không hạ precision floor chỉ để phát hiện nhiều hơn.

## 11. T0 evidence checklist

- [x] Taxonomy và reason codes.
- [x] Causal replay rule.
- [x] Sampling/split/leakage policy.
- [x] Metric và threshold-selection policy.
- [x] Synthetic scenario catalog và schema manifest.
- [x] Owner reference set ban đầu: 2 UP và 2 DOWN đã xác minh public kline/UTC/checksum; tách khỏi mọi metric split.
- [x] Dataset public thực tế đạt minimum count: 601 mẫu, 43 symbol, concentration tối đa 10.32%.
- [x] Dual-review/kappa hoàn tất: kappa 0.8199; hai reviewer đều đạt minimum cho cả sáu lớp.
- [x] Continuous untouched corpus hoàn tất: 43 symbol, mỗi symbol >=24 giờ, checksum hợp lệ và không dùng để tune.
- [x] Chủ dự án duyệt metric targets.

## 12. T2 historical-calibration labeling protocol

- Calibration dataset dùng public historical REST backfill 1m và causal replay; mặc định tối đa
  7 ngày mỗi run. Không yêu cầu chờ wall-clock để thu dữ liệu gán nhãn.
- Historical replay chỉ sử dụng dữ liệu có close time nhỏ hơn evaluation time. Hai purge gap 90 phút
  được đặt giữa calibration/validation và validation/holdout.
- Book, mark, funding và basis lịch sử không được suy diễn. Dataset gán nhãn trend dùng
  `CANDLE_5M_QUOTE_VOLUME_PROXY` cho liquidity bucket; execution fields proxy không được dùng để
  tuyên bố chất lượng thực thi.
- `INSUFFICIENT` được bổ sung bằng 20 controlled contract fixtures, chia đều cho năm lỗi:
  thiếu warm-up, candle gap, duplicate candle, open/future candle và invalid OHLC.
- Controlled fixtures vẫn phải được hai reviewer blind độc lập đánh nhãn; manifest mutation chỉ được
  mở sau khi cả hai review hoàn tất.
- Packet live tiếp theo dùng quota theo per-class shortage. Stratum đã đủ minimum không được tiếp tục
  chiếm quota; `SPIKE_REVERSAL` và `CHOP` dùng chung mining stratum nhưng vẫn được reviewer phân lớp.
- Khi mọi shortage bằng 0, packet generator phải dừng và không tạo thêm packet.
- Threshold selection chỉ chuyển sang `READY` sau khi corpus consensus tổng hợp đạt minimum của cả sáu
  lớp và từng vòng dual-review đạt Cohen's kappa tối thiểu `0.70`.
- Packet mới phải nhận toàn bộ packet consensus trước làm exclusion input; mọi interval cùng symbol bị
  overlap đều bị loại trước selection. Không được cộng cùng cửa sổ hai lần dù sample ID/split khác nhau.
- Live REST chỉ còn là smoke 15–30 phút cho scheduler, closed-candle, retry/rate-limit và delivery.
  T5 production shadow 6 giờ vẫn là gate vận hành riêng, không phải nguồn calibration label.
