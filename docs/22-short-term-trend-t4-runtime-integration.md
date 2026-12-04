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

Production alert composition remains **NO_GO**. The current T2 evidence artifact has
`production_decision=NO_GO` and contains no approved frozen scorer. T4 therefore does
not invent thresholds and does not instantiate a production trend runtime in
`compose_service`. `TREND_ALERT_ENABLED=true` continues to fail configuration unless
an artifact with the exact SHA-256, schema and `GO` decision is supplied.

The present T2 artifact contract serializes lifecycle thresholds only; it does not
serialize the frozen bucket boundaries, empirical CDFs, veto policy and execution
policy required to reconstruct `score_trend`. Consequently an end-to-end production
WebSocket subscription cannot be truthfully composed yet. Passing an arbitrary
runtime is rejected unless it is created by the composition factory with the actual
shared periodic arbiter and its immutable mode and policy hash match validated
settings. Production composition is explicitly unavailable until the scorer schema
exists; a lifecycle-only `GO` file plus an arbitrary evaluator is never accepted.

The runtime accepts a `TrendEvaluator` only through explicit composition. T5 may use
this seam for shadow collection after a reviewed evaluator artifact exists.

## Executable checks

- strict closed-1m parser and malformed/open-frame rejection;
- exact 75-candle warm-up and generation reset;
- disabled equivalence and shadow no-send behavior;
- lifecycle evaluation after warm-up;
- periodic priority over bounded background verification;
- bounded start/shutdown health state;
- all T1–T4, Rapid and periodic regression tests remain required before release.
