# T0 Final Evidence — 2026-12-05

Trạng thái: **PASS / GO CHO T1**

Nguồn chi tiết local, không commit raw market history:

- `.t0-data/full-v1/evidence/t0-final-audit.json`
- SHA-256: `d960bfbcd1a9964945e39668d6b3d754cd6cee57bcb75ef97aeb64ede8bd2e68`

## Kết quả

- Tổng mẫu độc lập: 601.
- Symbol: 43; concentration tối đa: 10.32%.
- Sample ID overlap: 0.
- Temporal validation errors: 0 cho cả hai reviewer.
- Reviewer A: UP 47, DOWN 48, SPIKE_REVERSAL 64, CHOP 140, NO_TREND 282, INSUFFICIENT 20.
- Reviewer B: UP 40, DOWN 41, SPIKE_REVERSAL 81, CHOP 94, NO_TREND 325, INSUFFICIENT 20.
- Cohen's kappa: 0.8199134269; ngưỡng yêu cầu >=0.70.
- Packet source-hash integrity: PASS, 601/601.
- Global split/purge: PASS; không mixed group, không violation 90 phút.
- Continuous untouched corpus: PASS; 43 symbol, mỗi symbol >=24 giờ, checksum hợp lệ.
- Owner reference: PASS; 4/4 có 75m pre-roll và checksum có thể đối chiếu.

## Per-class agreement

| Lớp | Agreed |
|---|---:|
| UP | 38 |
| DOWN | 41 |
| NO_TREND | 279 |
| SPIKE_REVERSAL | 56 |
| CHOP | 93 |
| INSUFFICIENT | 20 |

Evidence được tạo offline từ raw caches đã thu thập; không gọi network trong combine/audit và không sửa nhãn reviewer.
