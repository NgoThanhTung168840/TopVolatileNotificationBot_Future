# T3 — State, verification and notification infrastructure

Status: **implemented; owner-baseline production policy approved 2026-12-06**.

T3 adds infrastructure only. It does not connect the detector to `service.py`; that is T4.
The legacy five-minute report and Rapid modules are unchanged.

## Contracts implemented

- One lifecycle per symbol: `NEUTRAL → FORMING → CONFIRMED_UP/DOWN → ACCELERATING →
  WEAKENING → ENDED → NEUTRAL`.
- An opposite observation weakens an active trend but cannot immediately flip direction.
- Confirmation counters and all thresholds belong to a supplied policy. T3 contains no
  production threshold.
- State updates use generation and version CAS. Delivery state is committed only after a
  successful Telegram response.
- The bounded queue coalesces newer observations per symbol and rejects stale leases.
- REST verification requires exactly 75 closed, continuous one-minute candles, recomputes T1
  features and T2 score, validates the frozen policy hash and applies execution gates.
- Timeout, 418, 429, stale data, schema errors and generation changes fail closed with distinct
  reason codes.
- Alert wording is observational and contains no direct trade instruction.

## Production gate

`TREND_ALERT_ENABLED` defaults to `false`. Enabling it requires both an artifact path and an
explicit SHA-256 digest. The owner-approved v1 production artifact supplies the detector,
lifecycle and execution gates. The earlier statistical T2 calibration remains `NO_GO`; therefore
the initial release is an observed owner-baseline rollout and makes no corpus-wide metric claim.

## Verification

`tests/test_trend_t3.py` covers lifecycle symmetry, no single-observation flip, end/re-arm,
generation invalidation, CAS, queue coalescing/eviction and configuration fail-closed behavior.
Ruff and mypy cover the new modules. Existing Rapid regression was started but the known Windows
async-suite shutdown hang prevented that combined invocation from completing; T4/full integration
must rerun it with the repository's bounded regression procedure.
