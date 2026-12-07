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
    assert output == {"count": 1}


@pytest.fixture
def replay_audit(tmp_path, monkeypatch):
    from drug_criteria.verify import audit_output

    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    (tmp_path / ".gitignore").write_text("data/raw/\n")
    monkeypatch.setattr(audit_output, "BASE", tmp_path)
    return tmp_path / "data/raw/material-audit/history/replay.json"


def test_cli_writes_detail_atomically_only_under_private_audit(replay_audit, monkeypatch, capsys):
    from drug_criteria.cli import replay_ledger

    replay_audit.parent.mkdir(parents=True)
    original = replay_audit.parents[4] / "original.json"
    original.write_text("fixture")
    replay_audit.hardlink_to(original)
    argv = ["replay_ledger", str(FIXTURE), "--as-of", "20260308", "--code", "00003", "--private-output"]
    monkeypatch.setattr(sys, "argv", [*argv, str(replay_audit)])
    replay_ledger.main()
    assert json.loads(capsys.readouterr().out) == {"count": 1}
    output = json.loads(replay_audit.read_text())
    assert output["segments"][0]["key"]["valid_to"] == "20260309"
    assert output["editions"][1]["notice"] == "2026-2"
    assert original.read_text() == "fixture"
    monkeypatch.setattr(sys, "argv", [*argv, str(original)])
    with pytest.raises(SystemExit, match="1"):
        replay_ledger.main()
    assert not capsys.readouterr().out


def test_copayment_scope_decimal_and_nested_attachment():
    source = FIXTURE.with_name("copayment.json")
    ledger = ledger_from_json(**json.loads(source.read_text()))
    clinic, hospital = ledger.replay("20260101")
    assert clinic.key.identity.value == hospital.key.identity.value == "2.가.(1)"
    assert (clinic.key.identity.scope, hospital.key.identity.scope) == ("clinic", "hospital")
    rate = assignments(hospital)["rate"]
    assert (rate.value, rate.unit) == ("40.5", "percent")
    assert (rate.evidence.member, rate.evidence.row, rate.evidence.column) == ("schedule.xlsx", 9, 3)


@pytest.mark.parametrize(("date", "code", "state"), [
    ("20260308", "00003", "시행 중"),
    ("20260309", "00003", "종료"),
    ("20260101", "00003", "해당일 확인 불가"),
    ("20260308", "00000", "해당일 확인 불가"),
])
def test_cli_reports_code_state(date, code, state, replay_audit, monkeypatch, capsys):
    from drug_criteria.cli import replay_ledger

    args = ["replay_ledger", str(FIXTURE), "--as-of", date, "--code", code, "--state"]
    monkeypatch.setattr(sys, "argv", args)
    with pytest.raises(SystemExit, match="2"):
        replay_ledger.main()
    assert code not in capsys.readouterr().out
    monkeypatch.setattr(sys, "argv", [*args, "--private-output", str(replay_audit)])
    replay_ledger.main()
    assert not capsys.readouterr().out
    assert json.loads(replay_audit.read_text())["state"] == state


def test_state_distinguishes_in_window_start_end_gap_and_outside_coverage(data):
    from drug_criteria.cli.replay_ledger import code_state

    baseline, delta, _ = data["editions"]
    first = dict(baseline, effective_date="20200901", issued_date="20200826", events=[])
    new = next(event for event in delta["events"] if event["operation"] == "new")
    second = dict(delta, effective_date="20201001", issued_date="20200925",
                  events=[dict(new, key=dict(new["key"], value="B3030033"))])
    continuous = ledger_from_json(**{**data, "editions": [first, second], "covered_until": "20201101"})
    assert code_state(continuous, "B3030033", "20200930") == "시행 전"
    assert code_state(continuous, "B3030033", "20201001") == "시행 중"
    assert code_state(continuous, "B3030033", "20201101") == "해당일 확인 불가"
    clipped = ledger_from_json(**{**data, "covered_from": "20260310"})
    assert code_state(clipped, "00003", "20260311") == "종료"
    full = dict(first, effective_date="20260401", issued_date="20260401")
    separate = ledger_from_json(**{**data, "editions": [full], "covered_until": "20260501"})
    assert code_state(separate, "00003", "20260401") == "해당일 확인 불가"


def test_documented_october_window_reuses_september_baseline(data):
    contract = Path(__file__).parents[1] / "drug_criteria" / "contracts" / "ledger_contract.md"
    document = contract.read_text()
    for field in ("covered_from", "replay_introduction", "first_listing", "uncertainty"):
        assert f"`{field}`" in document
    example_section = document.split("### Clipped October view", 1)[1]
    example = json.loads(example_section.split("```json", 1)[1].split("```", 1)[0])
    baseline = data["editions"][0]
    baseline.update(issued_date="20200827", effective_date="20200901")
    original = {**data, "editions": [baseline], "covered_until": example["covered_until"]}
    assert segment(ledger_from_json(**original), "20200930").key.valid_from == "20200901"
    clipped = ledger_from_json(**{**original, **example})
    with pytest.raises(ValueError):
        clipped.replay("20200930")
    assert segment(clipped, "20201001").key.valid_from == "20201001"
    with pytest.raises(ValueError):
        clipped.replay("20201101")


@pytest.mark.parametrize("listed,day", [
    ("20200910", "20200911"),
    ("20200930", "20200930"),
    (None, "20200930"),
])
def test_listing_only_cannot_open_an_operative_span(data, listed, day):
    from drug_criteria.cli.replay_ledger import code_state

    baseline, delta, _ = data["editions"]
    baseline.update(effective_date="20200901", issued_date="20200826", events=[])
    new = next(event for event in delta["events"] if event["operation"] == "new")
    delta.update(effective_date="20201001", issued_date="20200925", events=[new])
    new["replay_introduction"] = True
    if listed is not None:
        new["first_listing"] = {"date": listed, "evidence": new["evidence"]}
    ledger = ledger_from_json(**{**data, "editions": [baseline, delta], "covered_until": "20201101"})
    code = new["key"]["value"]
    assert code_state(ledger, code, day) == "해당일 확인 불가"
    assert not ledger.replay(day)
    assert code_state(ledger, code, "20201001") == "시행 중"
    assert {segment.key.valid_from for segment in ledger.replay("20201001")} == {"20201001"}


def ledger_event(data, event_id):
    return next(event for edition in data["editions"] for event in edition["events"] if event["id"] == event_id)


def test_delete_disposition_is_optional_validated_and_replayed(data):
    event = ledger_event(data, "e2-5")
    assert segment(ledger_from_json(**data), "20260309", "00003") is None
    event["disposition"] = dict(value="비급여 전환", evidence=event["evidence"])
    ended = next(row for row in ledger_from_json(**data).replay("20260309", include_ended=True)
                 if row.key.identity.value == "00003")
    assert (ended.status, ended.disposition.value, ended.disposition.evidence.row) == ("ended", "비급여 전환", event["evidence"]["row"])
    for wrong in (dict(value="unknown", evidence=event["evidence"]),
                  dict(value="급여 전환", evidence=dict(event["evidence"], sha256="a" * 64))):
        event["disposition"] = wrong
        with pytest.raises(ValueError):
            ledger_from_json(**data).replay("20260309")
    del event["disposition"]
    ledger_event(data, "e2-3")["disposition"] = dict(value="급여 전환", evidence=event["evidence"])
    with pytest.raises(ValueError):
        ledger_from_json(**data).replay("20260309")


def test_assignment_note_is_optional_validated_and_carried(data):
    field = ledger_event(data, "e2-2")["patch"][0]
    other = data["editions"][0]["events"][0]["evidence"]
    field["note"] = dict(text="earlier editions print another amount", evidence=[other])
    ledger = ledger_from_json(**data)
    assert assignments(segment(ledger, "20260202"))["amount"].note is None
    data["editions"][2]["events"] = [event for event in data["editions"][2]["events"] if event["id"] != "e3-2"]
    ledger = ledger_from_json(**data)
    noted = assignments(segment(ledger, "20260202"))["amount"]
    assert (noted.value, noted.note.text, noted.note.evidence[0].edition_id) == (field["value"], field["note"]["text"], "tariff-1")
    field["note"] = dict(field["note"], evidence=[dict(other, sha256="3" * 64)])
    with pytest.raises(ValueError, match="Unresolved field note evidence"):
        ledger_from_json(**data).replay("20260202")
    field["note"] = dict(field["note"], evidence=[other, other])
    with pytest.raises(ValueError, match="distinct evidence"):
        ledger_from_json(**data)
    field["note"] = dict(text="", evidence=[other])
    with pytest.raises(ValueError):
        ledger_from_json(**data)
