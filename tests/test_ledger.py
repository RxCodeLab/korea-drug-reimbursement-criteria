from copy import deepcopy
import json
from pathlib import Path
import subprocess
import sys

import pytest

from drug_criteria.contracts.ledger import ledger_from_json


FIXTURE = Path(__file__).parent / "fixtures" / "ledger" / "tariff.json"


@pytest.fixture
def data():
    return json.loads(FIXTURE.read_text())


def segment(ledger, day, code="001.02", scope="clinic"):
    return next((row for row in ledger.replay(day)
                 if (row.key.identity.value, row.key.identity.scope) == (code, scope)), None)


def assignments(row):
    return {field.name: field for field in row.assignments}


def test_replay_preserves_effective_dates_scope_and_assignment_provenance(data):
    ledger = ledger_from_json(**data)
    baseline = segment(ledger, "20260131")
    assert (baseline.key.valid_from, baseline.key.valid_to) == ("20260105", "20260201")
    assert assignments(baseline)["amount"].value == "8.50"
    corrected = segment(ledger, "20260201")
    assert corrected.event_id == "e3-2"
    assert assignments(corrected)["amount"].value == "7.26"
    assert assignments(corrected)["amount"].evidence.edition_id == "tariff-3"
    assert assignments(corrected)["label"].evidence.edition_id == "tariff-1"
    suspended = segment(ledger, "20260203")
    assert suspended.status == "suspended"
    assert suspended.key.valid_to == "20260207"
    resumed = segment(ledger, "20260207")
    assert resumed.status == "active"
    assert resumed.effective_evidence.column == 4
    assert resumed.key.valid_to == "20260401"
    assert assignments(resumed)["amount"].value == "7.65"
    assert assignments(segment(ledger, "20260207", scope="hospital"))["amount"].value == "9.42"
    assert segment(ledger, "20260131", "00003") is None
    assert segment(ledger, "20260308", "00003").key.valid_to == "20260309"
    assert segment(ledger, "20260309", "00003") is None


@pytest.mark.parametrize("date", ["20260104", "20260401", "20260231", "2026-02-01"])
def test_rejects_unverified_or_invalid_dates(data, date):
    with pytest.raises(ValueError):
        ledger_from_json(**data).replay(date)


def test_rejects_edition_reordering_and_missing_sequence(data):
    data["editions"][1:] = reversed(data["editions"][1:])
    with pytest.raises(ValueError, match="Out-of-order or missing edition"):
        ledger_from_json(**data)


def test_rejects_reversed_row_dates(data):
    data["editions"][1]["events"][2:] = reversed(data["editions"][1]["events"][2:])
    with pytest.raises(ValueError, match="Out-of-order event"):
        ledger_from_json(**data).replay("20260215")


def test_rejects_duplicate_event_with_fresh_id(data):
    events = data["editions"][1]["events"]
    duplicate = {**events[0], "id": "separate-id", "order": 3}
    events.insert(1, duplicate)
    with pytest.raises(ValueError, match="Duplicate event operation"):
        ledger_from_json(**data).replay("20260215")


def test_rejects_duplicate_id(data):
    events = data["editions"][1]["events"]
    events[1]["id"] = events[0]["id"]
    with pytest.raises(ValueError, match="Duplicate event ID"):
        ledger_from_json(**data).replay("20260215")


@pytest.mark.parametrize("target", ["missing", "e1-2", "e3-2"])
def test_rejects_unresolved_baseline_or_self_correction(data, target):
    data["editions"][2]["events"][0]["corrects"] = target
    with pytest.raises(ValueError, match="corrected event|earlier delta edition"):
        ledger_from_json(**data).replay("20260215")


def test_rejects_already_corrected_event(data):
    events = data["editions"][2]["events"]
    second_correction = deepcopy(events[0])
    second_correction["id"] = "another-correction"
    second_correction["patch"][0]["value"] = "7.25"
    events.insert(1, second_correction)
    with pytest.raises(ValueError, match="already corrected"):
        ledger_from_json(**data).replay("20260215")


def test_same_day_requires_explicit_order(data):
    events = data["editions"][1]["events"]
    change = deepcopy(events[0])
    change["id"] = "late-change"
    change["patch"][0]["value"] = "7.50"
    events.insert(1, change)
    with pytest.raises(ValueError, match="unordered same-day"):
        ledger_from_json(**data).replay("20260201")
    events[0]["order"], change["order"] = 1, 2
    assert assignments(segment(ledger_from_json(**data), "20260201"))["amount"].value == "7.50"


def test_rejects_dangling_evidence_even_before_effective_date(data):
    data["editions"][1]["events"][3]["effective_evidence"]["sha256"] = "a" * 64
    with pytest.raises(ValueError, match="Unresolved event evidence"):
        ledger_from_json(**data).replay("20260105")


def test_explicit_clear_and_missing_assignment_differ(data):
    correction = data["editions"][2]["events"][0]
    correction["patch"][0].update(value=None, unit=None)
    row = segment(ledger_from_json(**data), "20260201")
    assert assignments(row)["amount"].value is None
    assert "copayment_rate" not in assignments(row)
    assert assignments(row)["label"].evidence.edition_id == "tariff-1"


def test_rejects_float_or_unknown_schema_field(data):
    field = data["editions"][0]["events"][0]["patch"][0]
    field["value"] = 8.5
    with pytest.raises(ValueError, match="strings or null"):
        ledger_from_json(**data)
    field.update(value="8.5", unit_name="points")
    with pytest.raises(TypeError):
        ledger_from_json(**data)


def test_cli_replays_one_code():
    result = subprocess.run(
        [sys.executable, "-m", "drug_criteria.cli.replay_ledger", str(FIXTURE),
         "--as-of", "20260308", "--code", "00003"],
        check=True, capture_output=True, text=True,
    )
    output = json.loads(result.stdout)
    assert output["count"] == 1
    assert output["segments"][0]["key"]["valid_to"] == "20260309"
    assert output["editions"][1]["notice"] == "2026-2"


def test_copayment_scope_decimal_and_nested_attachment():
    source = FIXTURE.with_name("copayment.json")
    ledger = ledger_from_json(**json.loads(source.read_text()))
    clinic, hospital = ledger.replay("20260101")
    assert clinic.key.identity.value == hospital.key.identity.value == "2.가.(1)"
    assert (clinic.key.identity.scope, hospital.key.identity.scope) == ("clinic", "hospital")
    rate = assignments(hospital)["rate"]
    assert (rate.value, rate.unit) == ("40.5", "percent")
    assert (rate.evidence.member, rate.evidence.row, rate.evidence.column) == ("schedule.xlsx", 9, 3)
