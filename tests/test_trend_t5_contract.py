from __future__ import annotations

import json
from copy import deepcopy
from pathlib import Path

import jsonschema
import pytest

ROOT = Path(__file__).resolve().parents[1]
TEMPLATE = ROOT / "docs/evidence/trend-t5-evidence-template.json"
SCHEMA = ROOT / "tests/fixtures/short_term_trend/manifests/t5-evidence.schema.json"
RUNBOOK = ROOT / "docs/19-short-term-trend-t5-shadow-pilot-runbook.md"


def test_t5_template_is_fail_closed_and_has_all_unique_gates() -> None:
    payload = json.loads(TEMPLATE.read_text(encoding="utf-8"))
    assert payload["schema_version"] == "trend-t5-evidence-v1"
    assert payload["production_decision"] == "NO_GO"
    assert payload["commit_sha"] == "0" * 40
    assert payload["config_fingerprint"] == "0" * 64
    gates = payload["gates"]
    assert len(gates) == 7
    assert len({gate["id"] for gate in gates}) == 7
    assert all(gate["status"] != "PASS" for gate in gates)
    assert all(gate["artifact_sha256"] is None for gate in gates)


def test_t5_schema_statuses_do_not_treat_blocked_as_pass() -> None:
    schema = json.loads(SCHEMA.read_text(encoding="utf-8"))
    gate = schema["$defs"]["gate"]["properties"]
    assert gate["status"]["enum"] == ["NOT_RUN", "RUNNING", "PASS", "FAIL", "BLOCKED"]
    assert schema["properties"]["production_decision"]["enum"] == ["NO_GO", "GO"]
    assert schema["properties"]["commit_sha"]["type"] == "string"
    assert schema["properties"]["config_fingerprint"]["type"] == "string"
    ordered = schema["properties"]["gates"]["prefixItems"]
    assert [item["allOf"][1]["properties"]["id"]["const"] for item in ordered] == [
        "G1_REPOSITORY",
        "G2_SHADOW_24H",
        "G3_LIVE_RECONCILIATION",
        "G4_TELEGRAM_CANARY",
        "G5_FAULT_ROLLBACK",
        "G6_PILOT_3_7D",
        "G7_OWNER_APPROVAL",
    ]


def test_t5_template_validates_against_executable_json_schema() -> None:
    schema = json.loads(SCHEMA.read_text(encoding="utf-8"))
    payload = json.loads(TEMPLATE.read_text(encoding="utf-8"))
    jsonschema.Draft202012Validator.check_schema(schema)
    jsonschema.validate(payload, schema)


@pytest.mark.parametrize(
    "mutation",
    [
        "missing_config",
        "wrong_order",
        "extra_gate_field",
        "pass_without_checksum",
        "pass_without_reviewer",
        "go_with_non_pass",
        "no_go_with_all_pass",
    ],
)
def test_t5_schema_rejects_invalid_evidence(mutation: str) -> None:
    schema = json.loads(SCHEMA.read_text(encoding="utf-8"))
    payload = json.loads(TEMPLATE.read_text(encoding="utf-8"))
    invalid = deepcopy(payload)
    if mutation == "missing_config":
        invalid.pop("config_fingerprint")
    elif mutation == "wrong_order":
        invalid["gates"][0], invalid["gates"][1] = invalid["gates"][1], invalid["gates"][0]
    elif mutation == "extra_gate_field":
        invalid["gates"][0]["unexpected"] = True
    elif mutation == "pass_without_checksum":
        invalid["gates"][0]["status"] = "PASS"
        invalid["gates"][0]["reviewer"] = "reviewer"
    elif mutation == "pass_without_reviewer":
        invalid["gates"][0]["status"] = "PASS"
        invalid["gates"][0]["artifact_sha256"] = "a" * 64
    elif mutation == "go_with_non_pass":
        invalid["production_decision"] = "GO"
    else:
        invalid["production_decision"] = "NO_GO"
        for gate in invalid["gates"]:
            gate["status"] = "PASS"
            gate["artifact_sha256"] = "a" * 64
            gate["reviewer"] = "reviewer"
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate(invalid, schema)


def test_t5_runbook_requires_real_time_and_keeps_features_disabled() -> None:
    text = RUNBOOK.read_text(encoding="utf-8")
    assert "TREND_ALERT_ENABLED=false" in text
    assert "RAPID_MOVE_ENABLED=false" in text
    assert "24 giờ wall-clock" in text
    assert "Không thay thế bằng replay nhanh hoặc fake clock" in text
    assert "production là **NO-GO**" in text
