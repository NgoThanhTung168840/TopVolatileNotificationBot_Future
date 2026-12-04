# R4 Repository Evidence — 2026-12-04

- Overall status: `NOT_RUN` for external acceptance; production `NO-GO`
- Branch: `codex/rapid-r4-resilience-pilot`
- Commit: record final SHA after merge candidate is committed
- Environment: Windows, Python 3.12, hash-locked development dependencies
- Commands: `python -m ruff check src tests scripts`; `python -m mypy`; targeted pytest commands in handoff

| Gate | Status | Note |
|---|---|---|
| Repository static/security gates | PASS | Ruff, mypy, tracked-file security scan |
| Synthetic fault/load fixtures | PASS | Deterministic public-REST/queue/rate-cap fixtures |
| Accelerated joint soak | NOT_RUN | Test implemented; CI execution evidence required on async-capable runner |
| Live WSS reconciliation 30/30 | NOT_RUN | Explicit opt-in tool supplied; network run not performed |
| Real dry-run >=24h | NOT_RUN | Requires elapsed wall time and production-like host |
| Telegram test-chat canary | BLOCKED | No test-chat token/approval supplied |
| Pilot 3–7 days | NOT_RUN | Requires elapsed wall time and owner oversight |
| Baseline periodic readiness | NOT_RUN | Production-like comparison not executed |
| Approved configuration | NOT_RUN | Owner has not approved a redacted config digest |
| Rollback/outage/token-rotation drills | NOT_RUN | Operator execution required |
| Explicit production approval | NOT_RUN | Owner decision required |

Acceptance thresholds are frozen in [the R4 runbook](../13-rapid-move-pilot-runbook.md). No raw frame, price history, token, chat ID or token-bearing URL is stored in this evidence.

Accelerated fixtures and synthetic 30-window reconciliation are not labeled as live evidence. `RAPID_MOVE_ENABLED` remains false.
