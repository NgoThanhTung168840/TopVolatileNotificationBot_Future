# Rapid Move R4 Evidence Record

- Status: `NOT_RUN` (`NOT_RUN|PASS|FAIL|BLOCKED`)
- Commit: `<git sha>`
- UTC start/end: `<timestamps>`
- Environment: `<OS/Python/container/region; no secrets>`
- Redacted config digest: `<sha256>`
- Command: `<exact reproducible command>`
- Operator/reviewer: `<names>`

| Gate | Status | Evidence |
|---|---|---|
| Repository quality/regression | NOT_RUN | |
| Fault matrix | NOT_RUN | |
| Full-universe load | NOT_RUN | |
| Accelerated joint soak | NOT_RUN | |
| Live reconciliation 30/30 | NOT_RUN | |
| Real dry-run >=24h | NOT_RUN | |
| Telegram test-chat canary | BLOCKED | Token/test chat not supplied |
| Pilot 3–7 days | NOT_RUN | |
| Baseline periodic readiness | NOT_RUN | Output/state digest comparison required |
| Approved configuration | NOT_RUN | Redacted digest and owner sign-off required |
| Rollback/outage/token-rotation drills | NOT_RUN | |
| Explicit owner approval | NOT_RUN | |

## Measurements

- Queue max / worker max / ring max:
- Telegram accepted per rolling minute:
- Request-weight minimum headroom:
- E2E p50/p95/max:
- Tracemalloc baseline/end/peak:
- Pending named tasks after GC/shutdown:
- Periodic control/output/state digest before and after:
- Log file count/bytes and secret scan:

## Fault timeline

Record disconnect/reconnect at warm-up, confirmation, queued, leased, pre-send and during-send; invalid/schema/stale; 429/418; Telegram fail/ambiguous timeout. Never paste raw frames, URLs containing tokens, chat IDs or secrets.

## Decision

Production remains **NO-GO** unless every required row is `PASS`. Accelerated evidence is not a substitute for real 24h/pilot evidence.
