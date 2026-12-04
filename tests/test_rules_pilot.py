import os
import re
import subprocess
import sys
from collections import Counter
from copy import deepcopy
from decimal import Decimal as D
from functools import partial
from pathlib import Path
from types import SimpleNamespace

import pytest

from drug_criteria.cli.rules import compare_pilot, compare_revision
from drug_criteria.rules import evaluate as evaluator
from drug_criteria.rules.compare import boundary_cases, compare as compare_rules
from drug_criteria.storage.rule_review import load_mappings, load_review_aliases, load_revision, load_rule_schema, read_json

ROOT = Path(__file__).resolve().parents[1]
SCHEMA = load_rule_schema()
validate_rule = partial(evaluator.validate_rule, schema=SCHEMA)
validate_spans = partial(evaluator.validate_spans, schema=SCHEMA)
evaluate = partial(evaluator.evaluate, schema=SCHEMA)
compare = partial(compare_rules, schema=SCHEMA)


@pytest.fixture
def local_pilot():
    review_dir = Path(os.environ.get("RULE_REVIEW_DIR", ROOT / "data/rules"))
    l1_dir = Path(os.environ.get("RULE_L1_DIR", ROOT / "data/items"))
    if not (review_dir / "pilot_set.json").is_file():
        pytest.skip("로컬 규칙 파일럿이 없습니다.")
    return review_dir, l1_dir


TEXT = "표지 A 및 표지 B\n검사 X 역치 | 근거\n특별 조건\n승인\n미승인\n용량 제한"


def span(quote, start=None):
    start = TEXT.index(quote) if start is None else start
    return {"revision_id": "toy-revision", "start": start, "end": start + len(quote), "quote": quote}


def condition(kind, quote, **fields):
    return {"type": kind, "source": span(quote), **fields}


def fixture():
    rule = {
        "schema_version": 1, "item_id": "toy", "revision_id": "toy-revision",
        "when": {"type": "all", "conditions": [
            condition("lab", "검사 X 역치 | 근거", analyte="X", unit="u", comparator="gte", threshold=D("5.00")),
            {"type": "any", "conditions": [
                condition("diagnosis_code", "표지 A", value="A"),
                {"type": "not", "condition": condition("diagnosis_text", "표지 B", value="B")},
            ]},
        ]},
        "outcome": {"status": "covered", "source": span("승인"), "limits": [
            {"kind": "dose", "target": "예시", "unit": "u/회", "comparator": "lte",
             "threshold": 7, "source": span("용량 제한")},
        ]},
        "otherwise": {"status": "not_covered", "source": span("미승인")},
    }
    source = {"item_id": "toy", "revision_id": "toy-revision", "text": TEXT,
              "valid_from": "20261201", "valid_to": "20270101", "status": "in_force", "source": {}}
    return rule, source


def test_schema_validates_all_predicate_types():
    rule, source = fixture()
    inputs = [
        ("prior_therapy", {"therapy": "Y", "count": {"comparator": "gte", "threshold": 2},
                           "duration": {"comparator": "gte", "threshold": 1, "unit": "months"},
                           "failed": True, "result": "표지"}),
        ("age", {"unit": "years", "comparator": "gte", "threshold": 20}),
        ("line_of_therapy", {"comparator": "eq", "threshold": 2}),
        ("prescriber", {"value": "예시"}), ("institution", {"value": "예시"}),
        ("setting", {"value": "예시"}), ("concomitant_drug", {"value": "예시"}),
        ("time_window", {"event": "종료", "anchor": "시작", "unit": "days", "comparator": "lte", "threshold": 5}),
        ("dose", {"target": "예시", "unit": "u", "comparator": "lt", "threshold": 7}),
        ("duration", {"target": "예시", "unit": "days", "comparator": "lte", "threshold": 8}),
        ("measurement", {"target": "예시", "unit": "cm", "comparator": "gte", "threshold": 7}),
        ("count", {"target": "예시", "comparator": "lte", "threshold": 1}),
        ("clinical_fact", {"name": "예시", "value": True}),
        ("unresolved", {"ambiguous": "판단 근거 필요"}),
    ]
    rule["when"]["conditions"].extend(condition(kind, "특별 조건", **fields) for kind, fields in inputs)
    validate_spans(rule, source)


@pytest.mark.parametrize("mutation", [
    lambda rule: rule.update(schema_version=True),
    lambda rule: rule["when"]["conditions"][0].pop("unit"),
    lambda rule: rule["when"]["conditions"][0].update(comparator=">"),
    lambda rule: rule["when"]["conditions"][0].update(threshold=True),
    lambda rule: rule["when"]["conditions"][0].update(threshold=D("Infinity")),
    lambda rule: rule["when"]["conditions"][0].update(surprise=True),
    lambda rule: rule["when"].update(conditions=[]),
    lambda rule: rule["outcome"].update(status="selective_benefit", rate=101),
    lambda rule: rule["outcome"].update(rate=50),
    lambda rule: rule["outcome"]["limits"][0].pop("source"),
])
def test_schema_rejects_invalid_rules(mutation):
    rule, _ = fixture()
    mutation(rule)
    with pytest.raises(ValueError):
        validate_rule(rule)


def test_evaluate_and_trace():
    rule, source = fixture()
    facts = {"lab": {"X": {"": {"u": D("5.00")}}}, "diagnosis_code": ["A"], "diagnosis_text": ["B"]}
    result = evaluate(rule, facts, revision=source)
    assert result["outcome"]["status"] == "covered"
    assert result["outcome"]["limits"][0]["threshold"] == 7
    assert result["selected_branch"] == "main"
    assert [entry["result"] for entry in result["trace"]] == [True, True, True]

    facts["lab"]["X"][""]["u"] = D("4.999")
    denied = evaluate(rule, facts)
    assert denied["selected_branch"] == "otherwise"
    assert denied["outcome"]["status"] == "not_covered"
    facts["lab"]["X"][""] = {"different unit": 5}
    assert evaluate(rule, facts)["outcome"] is None
    facts["diagnosis_code"] = []
    assert evaluate(rule, facts)["outcome"]["status"] == "not_covered"


def test_prior_therapy_and_time_window():
    rule, _ = fixture()
    rule["when"] = {"type": "all", "conditions": [
        condition("prior_therapy", "표지 A", therapy="A", failed=True, result="표지",
                  count={"comparator": "gte", "threshold": 2},
                  duration={"comparator": "gte", "threshold": 2, "unit": "days"}),
        condition("time_window", "특별 조건", event="after", anchor="before", unit="hours",
                  comparator="lte", threshold=2),
    ]}
    facts = {"prior_therapy": {"A": {"received": True, "failed": True, "result": "표지",
                                     "count": 2, "duration": {"days": 2}}},
             "time_window": {"after": {"before": {"hours": 2}}}}
    assert evaluate(rule, facts)["outcome"]["status"] == "covered"
    facts["time_window"]["after"]["before"]["hours"] = D("2.001")
    assert evaluate(rule, facts)["outcome"]["status"] == "not_covered"
    facts["time_window"]["after"]["before"]["hours"] = 2
    facts["prior_therapy"]["A"].pop("failed")
    assert evaluate(rule, facts)["outcome"] is None


def test_exception_priority_and_ambiguity():
    rule, _ = fixture()
    lower = {"priority": 2, "when": condition("setting", "특별 조건", value="예시"),
             "outcome": {"status": "selective_benefit", "rate": 25, "source": span("승인")}}
    higher = {"priority": 4, "when": condition("clinical_fact", "특별 조건", name="예외", value=True),
              "outcome": {"status": "patient_pays_all", "source": span("미승인")}}
    rule["exceptions"] = [lower, higher]
    facts = {"setting": ["예시"], "clinical_fact": {"예외": True}}
    result = evaluate(rule, facts)
    assert result["outcome"]["status"] == "patient_pays_all"
    assert [step["branch"] for step in result["trace"]] == [4]
    facts["clinical_fact"]["예외"] = False
    assert evaluate(rule, facts)["outcome"]["rate"] == 25
    del facts["clinical_fact"]
    assert evaluate(rule, facts)["outcome"] is None
    facts["clinical_fact"] = {"예외": False}
    lower["outcome"] = {"source": span("승인"), "ambiguous": "다른 문서의 결과 필요"}
    assert evaluate(rule, facts)["outcome"] is None
    higher["priority"] = 2
    with pytest.raises(ValueError, match="우선순위"):
        validate_rule(rule)


@pytest.mark.parametrize("mutation", [
    lambda rule: rule["when"]["conditions"][0]["source"].update(quote="검사 X"),
    lambda rule: rule["when"]["conditions"][0]["source"].update(end=len(TEXT) + 1),
    lambda rule: rule["when"]["conditions"][0]["source"].update(start=0),
    lambda rule: rule["otherwise"]["source"].update(revision_id="other"),
    lambda rule: rule["outcome"]["limits"][0]["source"].update(quote="용량  제한"),
])
def test_exact_span_validation(mutation):
    rule, source = fixture()
    mutation(rule)
    with pytest.raises(ValueError, match="인용"):
        validate_spans(rule, source)


def test_revision_and_service_date_boundaries():
    rule, source = fixture()
    for day in ("20261201", "20261231"):
        validate_spans(rule, source, day)
    for day in ("20261130", "20270101", "20261232"):
        with pytest.raises(ValueError):
            validate_spans(rule, source, day)
    source["source"]["unverified_from"] = "20261215"
    validate_spans(rule, source, "20261214")
    with pytest.raises(ValueError, match="적용"):
        validate_spans(rule, source, "20261215")
    with pytest.raises(ValueError, match="리비전"):
        validate_spans(rule, {**source, "item_id": "other"})


def test_compare_normalizes_order_and_shows_boundary_disagreement():
    left, source = fixture()
    right = deepcopy(left)
    right["when"]["conditions"].reverse()
    right["when"]["conditions"][0]["conditions"].reverse()
    assert "검토 0건" in compare(left, right, source)
    right["when"]["conditions"][1]["comparator"] = "gt"
    report = compare(left, right, source)
    assert "검토 1건" in report
    assert "검사 X 역치 &#124; 근거" in report
    assert "이상" in report and "초과" in report
    assert "결과 차이 1건" in report
    cases = boundary_cases(left, right)
    assert [case["position"] for case in cases] == ["직전", "정확히", "직후"]
    assert [case["value"] for case in cases] == [D("4.99"), D("5"), D("5.01")]
    assert [case["different"] for case in cases] == [False, True, False]


def test_compare_aligns_overlapping_spans_and_reports_restructured_logic():
    left, source = fixture()
    right = deepcopy(left)
    right["when"]["type"] = "any"
    right["when"]["conditions"][0]["source"] = span("X 역치")
    report = compare(left, right, source)
    assert "일치 5건 · 검토 1건" in report
    assert report.count("| 조건 구조 |") == 1
    assert "그리고" in report and "또는" in report
    right["revision_id"] = "different"
    with pytest.raises(ValueError, match="리비전"):
        compare(left, right, source)


def test_compare_boundary_context_avoids_earlier_exception():
    left, _ = fixture()
    left["exceptions"] = [{
        "priority": 5, "when": condition("clinical_fact", "특별 조건", name="예외", value=True),
        "outcome": {"status": "patient_pays_all", "source": span("미승인")},
    }]
    right = deepcopy(left)
    right["when"]["conditions"][0]["comparator"] = "gt"
    cases = boundary_cases(left, right)
    assert all(case["facts"]["clinical_fact"]["예외"] is False for case in cases)
    assert sum(case["different"] for case in cases) == 1


def test_pilot_curation_and_l2_provenance(local_pilot):
    review_dir, l1_dir = local_pilot
    pilot = read_json(review_dir / "pilot_set.json")
    counts = Counter(item["stratum"] for item in pilot["items"])
    assert counts == {"약제": 3, "약제 일반원칙": 1, "보험급여 행위": 2, "보험급여 치료재료": 1,
                      "HIRA 항암요법": 2, "HIRA 심사지침": 1}
    revisions = {}
    for item in pilot["items"]:
        revision = load_revision(l1_dir / f"{item['series']}.jsonl", item)
        assert revision["status"] == "in_force" and revision["valid_to"] is None
        assert revision["valid_from"] <= pilot["as_of"]
        assert not revision.get("partial") and not revision["source"].get("partial")
        assert revision["title"] == item["title"]
        assert len(revision["text"]) == item["text_length"] <= 4000
        if item["series"] == "hira_onc":
            assert revision["verified_current"] is True
        revisions[item["revision_id"]] = revision
    assert len(revisions) == 10

    mappings = load_mappings()
    assert {entry["kind"] for entry in mappings} == {"ingredient", "diagnosis_code", "lab_analyte"}
    for entry in mappings:
        evidence = entry["source"]
        assert entry["omop_concept_id"] is None
        if entry["kind"] == "ingredient":
            record = read_json(ROOT / evidence["path"])
            assert record[evidence["field"]] == evidence["quote"]
            assert f"[{entry['code']}]" in evidence["quote"]
        else:
            revision = revisions[evidence["revision_id"]]
            assert revision["text"][evidence["start"]:evidence["end"]] == evidence["quote"]
            if entry["kind"] == "diagnosis_code":
                assert entry["code"] in evidence["quote"]


def test_compare_reports_missing_exception_and_group_ambiguity():
    left, source = fixture()
    right = deepcopy(left)
    right["exceptions"] = [{
        "priority": 5, "when": condition("clinical_fact", "특별 조건", name="예외", value=True),
        "outcome": {"source": span("미승인"), "ambiguous": "별도 문서 확인"},
    }]
    right["when"]["ambiguous"] = "조건 묶음 검토"
    report = compare(left, right, source)
    assert report.count("| 조건 구조 |") == 1 and "B 예외 5 결과" in report
    assert "별도 문서 확인" in report and "조건 묶음 검토" in report


def test_compare_probes_both_drafts_prior_therapy_count_thresholds():
    left, _ = fixture()
    left["when"] = condition("prior_therapy", "표지 A", therapy="예시", failed=True,
                             count={"comparator": "gte", "threshold": 2})
    right = deepcopy(left)
    right["when"]["count"]["threshold"] = 3
    cases = boundary_cases(left, right)
    assert {case["threshold"] for case in cases} == {2, 3}
    assert {case["value"] for case in cases if case["different"]} == {2}
    assert all(case["facts"]["prior_therapy"]["예시"]["received"] for case in cases)
    assert all(case["facts"]["prior_therapy"]["예시"]["failed"] for case in cases)


def test_compare_reorders_branches_that_reuse_the_same_quoted_predicate():
    left, source = fixture()
    lab, other = left["when"]["conditions"]
    left["when"] = {"type": "any", "conditions": [
        {"type": "all", "conditions": [lab, other["conditions"][0]]},
        {"type": "all", "conditions": [deepcopy(lab), other["conditions"][1]]},
    ]}
    right = deepcopy(left)
    right["when"]["conditions"].reverse()
    assert "검토 0건" in compare(left, right, source)


@pytest.mark.parametrize(("entry", "agreed"), [
    ("예시 조건", False),
    ({"target": "예시 조건"}, False),
    ({"target": "예시 조건", "confirmed_by_user": "20261205"}, True),
])
def test_compare_requires_user_confirmation_for_local_alias(tmp_path, entry, agreed):
    left, source = fixture()
    right = deepcopy(left)
    left["when"] = condition("clinical_fact", "특별 조건", name="예시 조건", value=True)
    right["when"] = condition("clinical_fact", "특별 조건", name="다른 이름", value=True)
    aliases = tmp_path / "aliases.json"
    aliases.write_text(evaluator.json_output({"toy-revision": {"clinical_fact": {"다른 이름": entry}}}),
                       encoding="utf-8")
    report = compare_revision(left, right, source, schema=SCHEMA, mappings=load_mappings(),
                              local_aliases=load_review_aliases(tmp_path), as_of=None)
    review = report.split("<details>", 1)[0]
    assert f"검토 {0 if agreed else 1}건" in report
    assert ("별칭 후보: 다른 이름 ↔ 예시 조건 (사용자 확인 전)" in review) is not agreed


def test_compare_import_defers_packaged_defaults():
    subprocess.run([sys.executable, "-c", """
import os
import sys

def audit(event, args):
    if event == "open" and not isinstance(args[0], int):
        path = os.fsdecode(args[0])
        assert not path.endswith(("l3_rule.schema.json", "l2_mappings.json")), path

sys.addaudithook(audit)
from drug_criteria.rules.compare import compare
"""], cwd=ROOT, check=True)


def test_direct_compare_defaults_to_packaged_schema_and_l2(monkeypatch):
    left, source = fixture()
    right = deepcopy(left)
    left["when"] = condition("lab", "검사 X 역치", analyte="혈청 페리틴",
                             comparator="gt", threshold=D("1"), unit="ng/mL")
    right["when"] = dict(left["when"], analyte="Ferritin")

    assert "검토 0건" in compare_rules(left, right, source)

    def unexpected_open(*args, **kwargs):
        pytest.fail("기본값을 불러온 뒤에는 파일을 다시 열지 않아야 합니다.")

    monkeypatch.setattr(Path, "open", unexpected_open)
    assert "검토 0건" in compare_rules(left, right, source)
    assert "검토 1건" in compare_rules(left, right, source, aliases={})


def test_pilot_excludes_reviewed_revisions(local_pilot):
    review_dir, _ = local_pilot
    decisions = Path(os.environ.get("RULE_REVIEW_DECISIONS", review_dir / "reviews/review_R9_G4_decisions.md"))
    if not decisions.is_file():
        pytest.skip(f"R9/G4 검토 판정 파일이 없습니다. {decisions}")
    review = decisions.read_text(encoding="utf-8")
    pilot = read_json(review_dir / "pilot_set.json")
    oncology = [item for item in pilot["items"] if item["series"] == "hira_onc"]
    assert oncology
    for item in oncology:
        assert item["revision_id"] not in review


def test_compare_real_pilot_drafts(local_pilot):
    review_dir, l1_dir = local_pilot
    expectations = review_dir / "expectations.json"
    if not expectations.is_file():
        pytest.skip(f"실제 초안 비교 기대값 파일이 없습니다. {expectations}")
    draft_dirs = [review_dir / "drafts" / side for side in ("sol", "terra")]
    if not all(directory.is_dir() for directory in draft_dirs):
        pytest.skip("로컬 규칙 초안이 없습니다.")
    pilot = read_json(review_dir / "pilot_set.json")
    items = {item["revision_id"]: item for item in pilot["items"]}
    local_aliases = load_review_aliases(review_dir)
    mappings = load_mappings()
    expected = read_json(expectations)
    cases = expected if isinstance(expected, list) else expected["cases"]
    assert cases
    if isinstance(expected, dict):
        for round_name, totals in expected["rounds"].items():
            args = SimpleNamespace(review_dir=review_dir, items=l1_dir, round=round_name)
            report = compare_pilot(args, SCHEMA, mappings)
            counts = re.findall(r"^일치 (\d+)건 · 검토 (\d+)건$", report, re.MULTILINE)
            assert len(counts) == len(items), round_name
            assert [sum(map(int, column)) for column in zip(*counts)] == totals, round_name
    for case in cases:
        revision_id = case["revision_id"]
        item = items[revision_id]
        revision = load_revision(l1_dir / f"{item['series']}.jsonl", item)
        left, right = [
            next(draft for path in directory.glob("*.json")
                 if (draft := read_json(path))["revision_id"] == revision_id)
            for directory in draft_dirs
        ]
        report = compare_revision(left, right, revision, schema=SCHEMA, mappings=mappings,
                                  local_aliases=local_aliases, as_of=pilot["as_of"])
        agreed, disputed = case["counts"]
        assert f"일치 {agreed}건 · 검토 {disputed}건" in report, revision_id
        review, agreed_section = report.split("<details>", 1)
        for phrase in case["agreed_contains"]:
            assert phrase in agreed_section, revision_id
        for phrase, count in case.get("review_contains", {}).items():
            assert review.count(phrase) == count, revision_id


def test_compare_outcome_limit_citation_and_value():
    left, source = fixture()
    right = deepcopy(left)
    limit = right["outcome"]["limits"][0]
    limit["source"] = span("제한")
    report = compare(left, right, source)
    assert "검토 0건" in report
    assert "용량 제한<br>제한" in report.split("<details>", 1)[1]
    limit["unit"] = "u/일"
    report = compare(left, right, source)
    assert "검토 1건" in report
    assert "| 기본 결과 |" in report.split("<details>", 1)[0]
