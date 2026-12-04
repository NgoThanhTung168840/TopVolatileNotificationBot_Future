# T0 — Requirement-to-test matrix

Trạng thái: **TEST DESIGN COMPLETE — TEST CODE THUỘC T1/T2**

| ID | Priority | Requirement | Fixture/input | Expected |
|---|---|---|---|---|
| T0-CON-01 | P0 | Chỉ closed 1m candle | cùng kline `x=false/true` | false không confirm; true nhận đúng một lần |
| T0-CON-02 | P0 | Chuỗi minute liên tục | gap/duplicate/out-of-order/future | evaluation INSUFFICIENT với reason chính xác |
| T0-CON-03 | P0 | Warm-up 75 candle | 74/75/76 candle | fail/pass/pass; chỉ dùng 75 cần thiết |
| T0-CON-04 | P0 | REST/WS reconciliation | exact/tolerance/mismatch | accept/accept/fail-closed |
| T0-FEA-01 | P0 | OLS slope và R² | hand-calculated linear/flat/noisy | đúng Decimal tolerance; không NaN |
| T0-FEA-02 | P0 | Robust volatility | baseline flat/outlier/normal | floor hoạt động; outlier không chi phối median/MAD |
| T0-FEA-03 | P0 | Efficiency | monotonic/chop/flat | 1-ish/low/0 |
| T0-FEA-04 | P0 | Progressive close | up/down/ties | denominator giữ ties; hai chiều đối xứng |
| T0-FEA-05 | P0 | Structure | HH-HL/LH-LL/mixed | score đúng công thức 50/50 |
| T0-FEA-06 | P0 | Pullback/single candle | smooth/pullback/spike | quality giảm đơn điệu; spike veto-able |
| T0-FEA-07 | P1 | RVOL/activity baseline | even blocks/zero median | ratio đúng hoặc unavailable, không default |
| T0-MET-01 | P0 | Scale invariance | OHLC × positive constant | invariant features không đổi |
| T0-MET-02 | P0 | Direction symmetry | mirror log returns | UP↔DOWN; magnitude giữ trong tolerance |
| T0-MET-03 | P0 | No look-ahead | append future candles | historical evaluations byte-equivalent |
| T0-MET-04 | P0 | Determinism | replay lặp lại/shuffled input | output giống nhau hoặc reject đúng contract |
| T0-LAB-01 | P0 | Label schema | valid/missing/unknown property | pass/fail/fail |
| T0-LAB-02 | P0 | Temporal order | onset/confirmable/end | `onset<=confirmable<=end` bắt buộc |
| T0-LAB-03 | P0 | Split leakage | overlap/purge/same symbol-day | violations được phát hiện |
| T0-LAB-04 | P1 | Dual review | agreement/disagreement | kappa báo cáo; <0.70 chặn calibration |
| T0-CAL-01 | P0 | CDF chỉ từ calibration | validation/holdout perturbation | mapping không đổi |
| T0-CAL-02 | P0 | Holdout sealed | threshold search audit | không tune trên holdout |
| T0-CAL-03 | P0 | Metrics | labeled replay | confusion, precision, recall, FPR, delay, CI |
| T0-ISO-01 | P0 | Periodic report độc lập | joint/control replay | schedule/score/Top3/state/output giống nhau |

## Golden scenarios hiện có

- `STT-SYN-UP-01`, `STT-SYN-DOWN-01`: symmetry seed.
- `STT-SYN-PULLBACK-01`: counter-candle hợp lệ.
- `STT-SYN-SPIKE-01`: liquidation-like spike/reversal.
- `STT-SYN-CHOP-01`: net positive nhưng path nhiễu.
- `STT-SYN-FLAT-01`: zero variance.
- `STT-SYN-GAP-01`: missing minute.

Catalog chỉ là seed contract; không được dùng để tuyên bố precision/recall hoặc chọn production threshold.
