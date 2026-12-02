# Release acceptance — 0.1.0

## Configuration matrix

| Mode | RUN_SERVICE | DRY_RUN | TELEGRAM_ENABLED | Secrets | Expected |
|---|---:|---:|---:|---|---|
| Validate | false | true | false | none | Validate config; no network |
| Fixture smoke | n/a | n/a | false | none | Parse committed public fixtures |
| Live Binance smoke | n/a | n/a | false | none | B01/B02/B03 public read-only only |
| Shadow | true | true | false | none | Scheduled analysis; no Telegram |
| Canary | true | false | true | token/main chat; admin optional | Requires explicit approval |

Operational logs are opt-in and restricted to `logs/<name>.log`, 10 MB × 3 backups and three-day retention by default.

## Reproducible acceptance

```powershell
python scripts/release_smoke.py
python scripts/release_smoke.py --live
cyclonedx-py environment --output-format JSON --output-file dist/sbom.cdx.json
pip-audit --require-hashes -r requirements-dev.lock
pip-licenses --format=json --output-file=dist/licenses.json
python scripts/check_licenses.py dist/licenses.json
python scripts/security_scan.py
python -m pip check
python -m pytest --cov --cov-report=term-missing
```

The live command prints counts and contract status only; it calls only Binance public time, exchange-info and all-symbol 24h ticker endpoints.

## Go / no-go checklist

- [x] Package, wheel/sdist, non-root container and verified systemd installation defined.
- [x] Standard CycloneDX SBOM, pinned vulnerability audit and fail-closed license policy automated.
- [x] Static endpoint/secret policy and fixture smoke automated.
- [x] No account/order endpoint or Binance API key.
- [ ] Reconcile 30 live snapshots.
- [ ] Complete a 3–7 day shadow/pilot and prove ≥99% SLO.
- [ ] Telegram canary with operator-provided secrets.
- [ ] Operator explicitly approves production.

Unchecked items are external gates. Release remains **NO-GO** until performed with real evidence and approved; CI does not simulate them.

