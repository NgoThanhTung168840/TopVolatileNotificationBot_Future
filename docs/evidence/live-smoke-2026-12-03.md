# Live smoke evidence — 2026-12-03

- Command: `python scripts/release_smoke.py --live`
- Network: reachable over HTTPS.
- Authentication: none.
- Account/order calls: 0.
- B01 public server time: contract passed.
- B02 public exchangeInfo: **failed closed** with `exchangeInfo symbol has an invalid format`.
- B03 ticker: fetched by the smoke command but reconciliation was not reported because B02 failed.
- Raw payload retained: no.
- Telegram attempted: no.
- Decision: **NO-GO**. Investigate the newly observed public symbol format, update contract/fixture/docs,
  and obtain approval before changing the allowlist. Do not weaken validation based on unreviewed live data.

External gates still outstanding: 30-snapshot reconciliation, 3–7 day pilot, Telegram canary,
token rotation rehearsal and explicit production approval.

