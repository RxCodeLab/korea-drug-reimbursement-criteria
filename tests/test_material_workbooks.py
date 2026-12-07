from hashlib import sha256
import os
from pathlib import Path

import pytest

from drug_criteria.contracts.ledger import ledger_from_json
from drug_criteria.l1 import material_ledger as materials
from drug_criteria.l1.ledger_schedule import window_snapshots
from drug_criteria.l1.material_history import build_october_window
from drug_criteria.parsing import material_december_annex, material_full, material_hira_reference
from drug_criteria.parsing.material_hira_reference import FutureReference
from drug_criteria.verify import material_bridges as bridges, material_current as current
from drug_criteria.verify.material_history import assert_shared_fields
from drug_criteria.verify.material_measurements import assignment_values, measure_projection
from drug_criteria.verify.material_snapshot import build_checked_ledger


HEADER = ("코드", "중분류", *material_full.HEADERS, "상한금액", "최초등재일", "적용일자", "비고")
PRICE_SHEET = "별지9.환율연동조정"


@pytest.fixture
def spreadsheet():
    if os.environ.get("MATERIAL_AUDIT_REQUIRED") == "1":
        import openpyxl as reader
        assert reader.__version__ == "3.1.5"
    else:
        reader = pytest.importorskip("openpyxl", reason="선택 설치 항목 openpyxl==3.1.5가 없습니다 (requirements-audit.txt).")
    if reader.__version__ != "3.1.5":
        pytest.skip("워크북 검증에는 openpyxl==3.1.5가 필요합니다 (requirements-audit.txt).")
    return reader.Workbook


def source_row(code, amount, day, *, note=None, title="분류 A", name="예시 제품"):
    return (code, title, "분류코드", name, "규격", "개", "업체", "재질", "공급사", amount, "20200901", day, note)


def save_full(spreadsheet, path, active=(), suspended=(), deleted=()):
    book = spreadsheet()
    book.remove(book.active)
    for sheet in sorted(material_full.CATEGORIES.keys() | material_full.OTHER_SHEETS):
        book.create_sheet(sheet)
    main = book["J군"]
    main.append(HEADER)
    for row in active:
        main.append(row)
    for section, rows in (("급여중지", suspended), ("삭제", deleted)):
        main.append((section,))
        main.append(HEADER)
        for row in rows:
            main.append(row)
    book.save(path)
    book.close()
    return sha256(path.read_bytes()).hexdigest()


@pytest.fixture
def originals(spreadsheet, tmp_path, monkeypatch):
    a, b, c, d = ("J000000" + str(n) for n in range(1, 5))
    before = save_full(spreadsheet, tmp_path / "fl-september", active=(
        source_row(a, 100, "20201101", note="2020-11-01 삭제 예정"),
        source_row(b, 200, "20200901"), source_row(d, 300, "20200901"),
        source_row(d, 310, "20200901"),
    ), suspended=(source_row(c, None, "20200901"),))
    after = save_full(spreadsheet, tmp_path / "fl-october", active=(
        source_row(a, 110, "20201101", note="2020-11-01 삭제 예정", title="분류 B"),
        source_row(c, 310, "20201001"), source_row(d, 300, "20200901"),
    ), suspended=(source_row(b, None, "20201009"),))
    annex = spreadsheet()
    sheet = annex.active
    sheet.title = PRICE_SHEET
    sheet.append((PRICE_SHEET,))
    sheet.append(("코드", "품명", "규격", "단위", "제조회사", "재질", "수입(판매)업소", "상한금액(V.A.T 포함)", "적용일자"))
    for code, price in ((a, 110), (b, 220)):
        sheet.append((code, "예시 제품", "규격", "개", "업체", "재질", "공급사", price, "20201001"))
    annex_path = tmp_path / "annex"
    annex.save(annex_path)
    annex.close()
    monkeypatch.setattr(materials, "SOURCES", (
        ("1", "2020-1", "20200827", "20200901", "september", before),
        ("2", "2020-2", "20200924", "20201001", "october", after),
    ))
    monkeypatch.setattr(materials, "OCTOBER_ANNEX", (annex_path.name, sha256(annex_path.read_bytes()).hexdigest()))
    return tmp_path


def by_code(ledger, day):
    return {row.key.identity.value: row for row in ledger.replay(day)}


def test_workbook_replay_resolves_prices_separately_and_checks_october_boundary(originals):
    audit = []
    data, counts = build_checked_ledger(originals, audit=audit)
    stage = ledger_from_json(**data)
    history = ledger_from_json(**build_october_window(data))
    with pytest.raises(ValueError, match="outside"):
        history.replay("20200930")
    for day in ("20201001", "20201008"):
        rows = by_code(stage, day)
        assert assignment_values(rows["J0000001"])["amount"] == "110"
        assert assignment_values(rows["J0000001"])["class_name"] == materials.UNKNOWN_STATE
        assert assignment_values(rows["J0000002"])["amount"] == "220"
        assert rows["J0000002"].status == "active"
        assert (rows["J0000003"].status, assignment_values(rows["J0000003"])["amount"]) == ("active", "310")
    suspended = by_code(history, "20201009")["J0000002"]
    assert suspended.status == "suspended" and assignment_values(suspended)["amount"] is None
    assert counts["ambiguous_codes"] == ["J0000004"]
    assert counts["field_resolutions"] == {"amount:proved": 2, "class_name:unconfirmed": 1}
    prior_and_replacement = audit[0]["fields"]["amount"]
    assert (prior_and_replacement["previous"]["edition_id"], prior_and_replacement["replacement"]["edition_id"]) == ("1", "2")
    assert prior_and_replacement["date_proof"]["column"] == 9
    agreement = assert_shared_fields(stage, history, "20201001", "20201101")
    assert len(agreement) == 31 and agreement["20201008"]["shared_codes"] == 3
    changed = next(event for event in data["editions"][1]["events"] if event["key"]["value"] == "J0000001")
    next(field for field in changed["patch"] if field["name"] == "amount")["value"] = "111"
    with pytest.raises(ValueError, match="필드 불일치"):
        assert_shared_fields(stage, ledger_from_json(**build_october_window(data)), "20201001", "20201101")


def test_replay_reports_ended_state_at_explicit_reference_date(originals, spreadsheet, monkeypatch):
    path = originals / "fl-october"
    digest = save_full(spreadsheet, path, active=(source_row("J0000002", 220, "20201001"),
                       source_row("J0000003", 310, "20201001")),
                       deleted=(source_row("J0000001", None, "20201009"),))
    first, second = materials.SOURCES
    monkeypatch.setattr(materials, "SOURCES", (first, (*second[:-1], digest)))
    data, _ = build_checked_ledger(originals)
    ledger = ledger_from_json(**data)
    snapshots = window_snapshots(ledger, "20201008", "20201031")
    assert measure_projection(ledger, snapshots, "20201008")["subject_states"]["active"] == 3
    measured = measure_projection(ledger, snapshots, "20201031")
    assert (measured["reference_date"], measured["subject_states"]["ended"]) == ("20201031", 1)
    assert measured["unique_replayed_codes"] == 3


def test_uncertain_field_uses_edition_boundary_and_both_conflicting_cells(originals, monkeypatch):
    real_prices = materials.october_prices(originals)
    real_prices.pop("J0000001")
    monkeypatch.setattr(materials, "october_prices", lambda _: real_prices)
    data, counts = build_checked_ledger(originals)
    ledger = ledger_from_json(**data)
    row = by_code(ledger, "20201001")["J0000001"]
    field = next(field for field in row.assignments if field.name == "class_name")
    assert field.value is None and row.effective_evidence is None
    assert field.uncertainty.kind == "conflicting_values_unknown_effective_date"
    assert field.uncertainty.evaluation_from == "20201001"
    assert (field.uncertainty.prior.edition_id, field.uncertainty.conflicting.edition_id) == ("1", "2")
    assert field.uncertainty.prior.column == field.uncertainty.conflicting.column == 2
    assert ledger.editions[1].attachments[1].url == materials.OCTOBER_ANNEX_URL
    assert counts["editions"][1]["fx_coverage"]["price_observation_missing"] == 0


def test_workbook_rejects_malformed_date_and_unreviewed_hash(spreadsheet, tmp_path):
    path = tmp_path / "invalid.xlsx"
    digest = save_full(spreadsheet, path, (source_row("J0000001", 100, "20200230"),))
    with pytest.raises(ValueError):
        material_full.snapshot(path, "1", digest)
    with pytest.raises(ValueError, match="첨부 해시"):
        material_full.snapshot(path, "1", "0" * 64)


def test_versioned_bridge_workbook_replays_only_dated_rows(spreadsheet, tmp_path, monkeypatch):
    from drug_criteria.verify.material_bridges import ANNEX_HASHES

    first = tmp_path / "before.xlsx"
    first_hash = save_full(spreadsheet, first, (source_row("J0000001", 100, "20200901"),))
    after = tmp_path / "after.xlsx"
    after_hash = save_full(spreadsheet, after, (source_row("J0000001", 110, "20201001"),))
    annex = spreadsheet()
    annex.active.title = PRICE_SHEET
    annex.active.append(("코드", "품명", "상한금액", "적용일자"))
    annex.active.append(("J0000001", "예시 제품", 100, "20200901"))
    annex.active.append(("J0000001", "예시 제품", 110, "20201001"))
    annex.active.append(("J0000001", "예시 제품", 120, "20201101"))
    annex.active.append(("J0000001", "예시 제품", 130, "20201301"))
    annex.active.append((None, "코드 없는 행", 130, "20201001"))
    annex.active.append(("J0000001", None, 130, "20201001"))
    annex.active.append(("J0000002", "종전 행 없음", 130, "20201001"))
    bundled = annex.create_sheet("별지 4 행위료포함")
    bundled.append(("코드 없는 묶음",))
    annex.save(tmp_path / "annex.xlsx")
    annex.close()
    digest = sha256((tmp_path / "annex.xlsx").read_bytes()).hexdigest()
    monkeypatch.setitem(ANNEX_HASHES, "annex.xlsx", digest)
    parsed = {"annex.xlsx": bridges.workbook_rows(tmp_path, "annex.xlsx")}
    measured = bridges.bridge(parsed, material_full.snapshot(first, "1", first_hash), "20200901",
                              material_full.snapshot(after, "2", after_hash), "20201001", ("annex.xlsx",), ())
    assert measured["checkpoint_comparison"]["agree_on_compared_fields"] == 1
    assert measured["invalid_dates"] == 1
    assert measured["deferred_after_checkpoint"] == {"change": 1}
    assert measured["source_files"] == {"annex.xlsx": digest}
    assert measured["annex_rows"]["annex.xlsx"] == {
        "rows_seen": 9, "header_rows": 1, "bundled_rows": 1, "uncoded_rows": 1, "missing_name_rows": 1,
        "invalid_dates": 1, "parsed": 4, "at_or_before_baseline": 1, "deferred": 1, "applied": 1,
        "unresolved_transition": 1,
    }
    (tmp_path / "annex.xlsx").write_bytes(b"not a workbook")
    with pytest.raises(ValueError, match="첨부 해시"):
        bridges.workbook_rows(tmp_path, "annex.xlsx")


def test_december_difference_partitions_future_rows_and_missing_rows():
    rows = {key: [{"operation": "change", "name": "예시 제품", "amount": 1, "category": None, "rate": None}]
            for key in ("agree", "differ", "future", "absent")}
    reference = {key: [dict(status="active", name="예시 제품", amount=amount, effective="20261201", scope="ordinary")]
                 for key, amount in (("agree", 1), ("differ", 2), ("reference-only", 1))}
    private = []
    result = current.compare_current(rows, reference, {"future": [FutureReference("suspended", "20270601", "ordinary")]}, {},
                                     {"future": {"20270601"}}, audit=private)
    assert [result[key] for key in ("agree", "differ", "future_reference_row_only", "no_reference_row", "only_hira")] == [1] * 5
    assert result["future_suspension_confirmed_in_annex"] == 1
    assert "future" not in result.values() and {row["code"] for row in private} == {"absent", "future"}


def test_december_inventories_deletions_and_opens_each_workbook_once(spreadsheet, tmp_path, monkeypatch):
    from collections import Counter
    from contextlib import contextmanager

    raw_codes = ["J0000001", "J0000002", "J0000003", "J0000004"]
    first, second, repost = "official1", "official2", "53234_7"
    for name, codes in ((first, raw_codes), (second, ()), (repost, raw_codes)):
        book = spreadsheet()
        book.active.title = "별지1"
        book.active.append((*material_december_annex.HEADER, "상한금액", "적용일자"))
        for code in codes:
            book.active.append((code, "예시", "S", "개", "업체", "재질", "수입", 1, current.DAY))
        book.save(tmp_path / name)
        book.close()
    book = spreadsheet()
    book.active.title = "삭제및삭제예정_품목"
    book.active.append(("코드", "적용일자"))
    for code in raw_codes[:2]:
        book.active.append((code, "20261201"))
    suspended = book.create_sheet("급여중지및급여중지예정_품목")
    suspended.append(("코드", "적용일자", "품명", "규격", "단위", "상한금액", "제조회사", "재질", "수입(판매)업소"))
    for code in raw_codes[1:3]:
        suspended.append((code, "20270601"))
    book.save(tmp_path / "reference")
    book.close()
    hashes = {name: sha256((tmp_path / name).read_bytes()).hexdigest() for name in (first, second, repost, "reference")}
    monkeypatch.setattr(current, "ANNEXES", {"2026-240": (first, {1: ("change", None)}),
                                          "2026-245": (second, {1: ("change", None)})})
    monkeypatch.setattr(current, "OFFICIAL_HASHES", hashes)
    monkeypatch.setattr(current, "HIRA_FILES", ("reference",))
    opens = Counter()
    open_workbook = material_hira_reference.open_workbook

    @contextmanager
    def counted(path, *args):
        opens[path.name] += 1
        with open_workbook(path, *args) as parsed:
            yield parsed

    monkeypatch.setattr(material_hira_reference, "open_workbook", counted)
    monkeypatch.setattr(material_december_annex, "open_workbook", counted)
    result = current.build_current(tmp_path, [])
    aggregate = result["effective_union_hira_master"]
    assert [aggregate[key] for key in ("deleted_reference_row_only", "future_and_deleted_reference_rows",
                                       "future_reference_row_only", "no_reference_row")] == [1, 1, 1, 1]
    assert opens == Counter({name: 1 for name in hashes})
    assert result["reference_hashes"] == {name: hashes[name] for name in ("reference", repost)}


def test_bridge_reuses_annexes_across_checkpoints(monkeypatch, tmp_path):
    opens = []

    def parse(_, name):
        opens.append(name)
        return [], bridges.Counter(), bridges.ANNEX_HASHES[name]

    monkeypatch.setattr(bridges, "snapshot", lambda *args, **kwargs: {})
    monkeypatch.setattr(bridges, "workbook_rows", parse)
    results = bridges.build_bridges(tmp_path, tmp_path)
    assert set(opens) == bridges.ANNEX_HASHES.keys() and len(opens) == len(set(opens))
    checkpoints = [result for result in results.values() if "mohw-360039-2" in result["annex_rows"]]
    assert len(checkpoints) == 2


def test_restricted_workbook_and_popup_are_excluded_from_relation_artifacts(
    originals, spreadsheet, monkeypatch, tmp_path,
):
    from drug_criteria.infra.common import atomic_json
    from drug_criteria.l1.benefit_records import revision_id
    from drug_criteria.verify import material_relations as relations

    popup = "".join(("SENTINEL", "_POPUP_", "PRIVATE"))
    restricted_row = "".join(("SENTINEL", "_WORKBOOK_", "PRIVATE"))
    restricted_code = "".join(("Z", "991", "1111"))
    code = "J0000001"

    def sample_item(item_id, text, publisher):
        start = "20200901"
        return dict(item_id=item_id, series="mohw_benefit", revision_id=revision_id(item_id, start, text),
                    path=[relations.MATERIAL_SECTION], status="in_force", valid_from=start, valid_to=None,
                    title="예시 기준", text=text, source=dict(publisher=publisher, notice_no="2020-1",
                    attachment_ordinal=1, attachment_sha256="a" * 64, url="https://www.law.go.kr/admRulInfoP.do?admRulSeq=1"))

    save_full(spreadsheet, originals / "reference.xlsx", active=(
        source_row(restricted_code, 9, "20201001", name=restricted_row),
    ))
    official = sample_item("test-official", code, "보건복지부")
    restricted = sample_item("test-restricted", f"{popup} {code} {restricted_code}", "건강보험심사평가원")
    claim = {"succession": [{}], "section_reviews": []}
    monkeypatch.setattr(relations, "checked_coil", lambda *args: {"decision": "succession"})
    real_grant = relations.criterion_grant
    monkeypatch.setattr(relations, "criterion_grant", lambda item, *args: (
        (tmp_path / "official.hwp", {}) if item is official else real_grant(item, *args)))
    monkeypatch.setattr(relations, "verified_cells", lambda *args: {"table": 0, "cells": [[1, 1]], "basis": "comparison"})
    report = relations.relation_report([official, restricted], originals, claim, {}, tmp_path, [],
                                       history_for=lambda _: {})
    assert len(report["links"]) == 1
    for name in ("report.json", "publication-input.json"):
        output = tmp_path / name
        atomic_json(output, report)
        content = output.read_text()
        assert all(marker not in content for marker in (popup, restricted_row, restricted_code))
    for fixture in (Path(__file__).parent / "fixtures").rglob("*"):
        if fixture.is_file():
            assert all(marker.encode() not in fixture.read_bytes() for marker in (popup, restricted_row, restricted_code))
    save_full(spreadsheet, originals / "fl-october", active=(source_row(restricted_code, 9, "20201001", name=restricted_row),))
    with pytest.raises(ValueError, match="첨부 해시"):
        relations.relation_report([restricted], originals, claim, {}, tmp_path, [], history_for=lambda _: {})


@pytest.mark.parametrize("deleted,disagree,outcome", [
    (None, True, "conflicting_reference_rows"),
    ("20261205", True, "reference_rows_superseded_by_deletion"),
    ("20261201", False, "conflicting_reference_rows"),
    ("20261129", False, "agree"),
    ("20270101", False, "agree"),
])
def test_december_checks_all_competing_rows_and_dated_deletions(deleted, disagree, outcome):
    public = dict(operation="change", name="예시 제품", amount=1, category=None, rate=None)
    matching = dict(status="active", name=public["name"], amount=1, effective="20261201", scope="ordinary")
    disputed = dict(matching, amount=2 if disagree else 1)
    deletions = {"J0000001": [("ordinary", deleted)]} if deleted else {}
    report = current.compare_current({"J0000001": [public]}, {"J0000001": [matching, disputed]},
                                     {}, deletions, {}, audit=None)
    outcomes = ("agree", "differ", "conflicting_reference_rows", "reference_rows_superseded_by_deletion")
    assert {name: report[name] for name in outcomes} == {name: int(name == outcome) for name in outcomes}


@pytest.mark.parametrize("scope,target,date,outcome", [
    ("off_label", "covered", "20261205", "agree"),
    ("ordinary", "off_label", "20261205", "agree"),
    ("off_label", "off_label", "20261205", "reference_rows_superseded_by_deletion"),
    ("ordinary", "covered", "20261201", "conflicting_reference_rows"),
    (None, "covered", "20261205", "unknown_deletion_scope_conflicts"),
    (None, "covered", "20270101", "agree"),
])
def test_deletion_records_keep_the_workbook_assignment_scope(tmp_path, spreadsheet, monkeypatch,
                                                           scope, target, date, outcome):
    code = "J0000001"
    workbook = spreadsheet()
    workbook.remove(workbook.active)
    for title in ("급여_품목(인체조직포함)", "허가초과_품목"):
        sheet = workbook.create_sheet(title)
        sheet.append(["코드", "품명", "규격", "단위", "상한금액", "제조회사", "재질", "제조·수입업소", "적용일자"])
        sheet.append([code, "예시 재료", None, None, 100, None, None, None, "20261201"])
    title = {"ordinary": "삭제및삭제예정_품목", "off_label": "허가초과삭제_품목", None: "범위미상삭제_품목"}[scope]
    deleted = workbook.create_sheet(title)
    deleted.append(["코드", "적용일자"])
    deleted.append([code, date])
    workbook.save(tmp_path / "fixture.xlsx")
    workbook.close()
    monkeypatch.setattr(current, "HIRA_FILES", ("fixture.xlsx",))
    ordinary, future, deletions, _ = material_hira_reference.current_reference_rows(tmp_path, current.HIRA_FILES, current.DAY)
    assert deletions[code] == [(scope, date)]
    official = {code: [dict(operation="change", name="예시 재료", amount=100, category=target, rate=None)]}
    result = current.compare_current(official, ordinary, future, deletions, {}, audit=None)
    outcomes = ("agree", "differ", "conflicting_reference_rows", "reference_rows_superseded_by_deletion",
                "unknown_deletion_scope_conflicts")
    assert {name: result[name] for name in outcomes} == {name: int(name == outcome) for name in outcomes}


@pytest.mark.parametrize(("category", "required", "other", "other_sheet"), [
    ("covered", "ordinary", "off_label", "허가초과_품목"),
    ("off_label", "off_label", "ordinary", "급여_품목(인체조직포함)"),
])
def test_december_never_substitutes_the_other_assignment_scope(
    tmp_path, spreadsheet, category, required, other, other_sheet,
):
    workbook = spreadsheet()
    sheet = workbook.active
    sheet.title = other_sheet
    sheet.append(("코드", "품명", "규격", "단위", "상한금액", "제조회사", "재질", "제조·수입업소", "적용일자"))
    sheet.append(("J0000001", "예시 품목", None, None, 100, None, None, None, "20261201"))
    sheet.append(("J0000002", "예시 품목", None, None, 100, None, None, None, "20270101"))
    sheet.append(("J0000004", "예시 품목", None, None, 100, None, None, None, "20261201"))
    deletion = workbook.create_sheet({"ordinary": "삭제및삭제예정_품목", "off_label": "허가초과삭제_품목"}[required])
    deletion.append(("코드", "적용일자"))
    deletion.append(("J0000001", "20261205"))
    unknown = workbook.create_sheet("범위미상삭제_품목")
    unknown.append(("코드", "적용일자"))
    unknown.append(("J0000003", "20270201"))
    other_deletion = workbook.create_sheet({"ordinary": "허가초과삭제_품목", "off_label": "삭제및삭제예정_품목"}[required])
    other_deletion.append(("코드", "적용일자"))
    other_deletion.append(("J0000005", "20261205"))
    workbook.save(tmp_path / "fixture.xlsx")
    workbook.close()

    reference, future, deleted, _ = material_hira_reference.current_reference_rows(
        tmp_path, ("fixture.xlsx",), current.DAY,
    )
    assert future["J0000002"] == [FutureReference("active", "20270101", other)]
    expected = dict(operation="change", name="예시 품목", amount=100, category=category, rate=None)
    audit = []
    official = {code: [expected] for code in ("J0000001", "J0000002", "J0000003", "J0000004", "J0000005")}
    report = current.compare_current(official, reference, future, deleted, {}, audit=audit)
    assert report["missing_required_scope"] == 3
    assert report["deleted_reference_row_only"] == 2
    assert all(report[key] == 0 for key in ("agree", "differ", "future_reference_row_only", "no_reference_row",
                                            "unknown_deletion_scope_conflicts"))
    assert audit[1]["future_reference_assignments"] == [{"status": "active", "date": "20270101", "scope": other}]


FIRST_LISTINGS = {
    "B3030033": "20201001",
    "C5430031": "20180901",
    "K4420011": "20200101",
    "K4420043": "20190801",
    "K4420062": "20190801",
    "K4420070": "20190801",
    "K4420172": "20190901",
    "K4420173": "20191001",
}


def test_first_listing_from_full_workbooks_precedes_later_price_date(originals, spreadsheet, monkeypatch):
    from drug_criteria.cli.replay_ledger import code_state

    def rows(listing_dates):
        return [(*source_row(code, 100, "20201001")[:10], listing, "20201001", None)
                for code, listing in listing_dates.items()]

    september, october = materials.SOURCES
    before = save_full(spreadsheet, originals / "fl-september", active=rows(
        {code: date for code, date in FIRST_LISTINGS.items() if code != "B3030033"}))
    after = save_full(spreadsheet, originals / "fl-october",
                      active=rows(dict(FIRST_LISTINGS, C5430031="20201001")))
    monkeypatch.setattr(materials, "SOURCES", ((*september[:-1], before), (*october[:-1], after)))
    data, counts = build_checked_ledger(originals)
    assert counts["editions"][1]["events"] == {"new": 8}
    first_listings = {event["key"]["value"]: event["first_listing"] for event in data["editions"][1]["events"]}
    assert {code: proof["date"] for code, proof in first_listings.items()} == FIRST_LISTINGS
    assert first_listings["C5430031"]["evidence"]["edition_id"] == september[0]
    assert all(proof["evidence"]["column"] == 11 for proof in first_listings.values())
    ledger = ledger_from_json(**data)
    for day in ("20200929", "20200930", "20201001", "20201002"):
        segments = by_code(ledger, day)
        for code in FIRST_LISTINGS:
            expected = ("시행 중" if day >= "20201001" else
                        "시행 전" if code == "B3030033" else "해당일 확인 불가")
            assert code_state(ledger, code, day) == expected
            assert (code in segments) == (expected == "시행 중")
            if code in segments:
                assert segments[code].status == "active"
                assert segments[code].key.valid_from == "20201001"
    first_listings["C5430031"]["evidence"]["sha256"] = "0" * 64
    with pytest.raises(ValueError, match="Unresolved first listing"):
        ledger_from_json(**data).code_states("C5430031", "20200930")
