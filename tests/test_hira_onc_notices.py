import json
import os
import shutil
from datetime import date, timedelta
from pathlib import Path

import pytest

from drug_criteria.contracts.coverage_dates import member_state
from drug_criteria.contracts.ledger import ledger_from_json
from drug_criteria.contracts.site_series import (
    notice_history_lines, notice_member, notice_steps, series_evidence, series_revision_date,
)
from drug_criteria.l1.hira_onc_notices import item_signature, text_digest
from drug_criteria.parsing.hira_onc_notices import addenda_dates, row_signature
from drug_criteria.contracts.onc_scope import resolutions
from drug_criteria.verify.onc_notices import (
    UNPROVED_NOTE, board_notices, intervals, latest_texts, notice_history, proof_horizon, reconciled_through,
)
from drug_criteria.verify.series import apply_notice_dates


ROOT = Path(__file__).resolve().parents[1]
RAW = ROOT / "data" / "raw_hira"
ITEMS = ROOT / "data" / "items" / "hira_onc.jsonl"
LEDGER = ROOT / "data" / "ledgers" / "hira_onc_notices.json"
BOARD = "https://www.hira.or.kr/bbsDummy.do?pgmid=HIRAA030023010000&brdScnBltNo=4&brdBltNo={}"
DIGEST = "a" * 64


def label(value):
    return f"{value[:4]}.{int(value[4:6])}.{int(value[6:])}."


def test_addenda_dates_read_only_the_addenda_section():
    text = ("1. 소세포폐암\n(제2011-106호: 2011.10.1.)\n부 칙\n이 공고는 2014년 12월 1일부터 시행한다.\n"
            "개정 공고 해설\n2015년 1월 1일부터 시행")
    assert addenda_dates(text) == ["20141201"]
    staged = "부칙\n1. 2011년 10월 1일부터 시행한다.\n2. 제2항은 2012년 1월 1일부터 시행한다."
    assert addenda_dates(staged) == ["20111001", "20120101"]
    assert addenda_dates("시행일 2014. 12. 1.") == []


def test_row_signature_drops_serial_marks_annotations_and_repeated_merged_values():
    headers = ["연번", "항암화학요법", "투여대상", "투여단계"]
    regimen = "<신설> etoposide+platinum\n(제2011-106호: 2011.10.1.)"
    rows = [["3", regimen, "LD", "1차"], ["3", regimen, "ED", "1차"]]
    assert row_signature(headers, rows) == "항암요법:etoposide+platinum투여대상:ld투여단계:1차|투여대상:ed"


def test_item_signature_matches_notice_row_and_ignores_footnotes():
    item = {
        "text": "연번: 3\n항암요법: etoposide+platinum\n(제2011-106호: 2011.10.1.)\n투여대상: LD\n투여단계: 1차\n"
                "연번: 3\n투여대상: ED\n주1) 각주는 비교하지 않음",
        "table_fields": {"연번": "3", "항암요법": "etoposide+platinum", "투여대상": "LD", "투여단계": "1차"},
        "footnotes": [{"text": "주1) 각주는 비교하지 않음"}],
    }
    headers = ["연번", "항암화학요법", "투여대상", "투여단계"]
    rows = [["3", "etoposide+platinum", "LD", "1차"], ["3", "etoposide+platinum", "ED", "1차"]]
    assert item_signature(item) == row_signature(headers, rows)
    changed = [["3", "etoposide+platinum", "LD", "2차"], ["3", "etoposide+platinum", "ED", "2차"]]
    assert item_signature(item) != row_signature(headers, changed)


def locator(edition, row):
    return {"edition_id": edition, "attachment": 1, "sha256": DIGEST, "table": "table-1", "row": row}


def key(item):
    return {"regime": "knhi", "issuer": "hira", "scheme": "onc_regimen", "level": "regimen", "value": item,
            "scope": "Ⅰ. 항암요법"}


def edition(number, notice, effective, events, kind="delta"):
    return {"id": str(number), "notice": notice, "publisher": "hira", "url": BOARD.format(number),
            "issued_date": effective, "effective_date": effective, "kind": kind, "sequence": number,
            "parser_version": "test", "input_sha256": DIGEST, "attachments": [{"ordinal": 1, "sha256": DIGEST}],
            "events": events}


def event(edition_id, item, operation, row, **extra):
    value = {"id": f"{edition_id}:{item}:{operation}", "key": key(item), "operation": operation,
             "evidence": locator(edition_id, row)}
    if operation != "delete":
        value["patch"] = [{"name": "text_sha256", "value": text_digest(item + edition_id),
                           "evidence": locator(edition_id, row)}]
    if operation == "new":
        value["replay_introduction"] = True
    return {**value, **extra}


def synthetic_ledger():
    return {
        "schema_version": 1, "feed_id": "hira:onc:notices", "regime": "knhi", "scheme": "onc_regimen",
        "scope": "test", "covered_until": "20261209",
        "editions": [
            edition(1, "2006-1", "20060109", [], kind="full"),
            edition(2, "2014-238", "20141201", [
                event("2", "A", "new", 1, first_listing={"date": "20060109", "evidence": locator("1", 4)}),
                event("2", "B", "new", 2),
                event("2", "C", "new", 5, first_listing={"date": "20141201", "evidence": locator("2", 5)}),
            ]),
            edition(3, "2025-256", "20251201", [
                event("3", "B", "delete", 7),
                event("3", "D", "new", 8, id="3:D:listed", order=1,
                      patch=[{"name": "listed", "value": "true", "evidence": locator("3", 8)}]),
                event("3", "D", "delete", 8, order=2),
            ]),
            edition(4, "2026-88", "20260402", [event("4", "A", "change", 3)]),
        ],
    }


def write_ledger(root, value):
    (root / "ledgers").mkdir(exist_ok=True)
    (root / "ledgers" / "hira_onc_notices.json").write_text(json.dumps(value), encoding="utf-8")


def test_notice_history_reports_current_notice_history_and_deletion(tmp_path):
    value = synthetic_ledger()
    ledger_from_json(**value)
    write_ledger(tmp_path, value)
    origins = {(BOARD.format(number), DIGEST, None) for number in range(1, 5)}
    current = notice_history(tmp_path, origins, "20261208")
    assert current["A"]["notice"] == "2026-88" and current["A"]["valid_from"] == "20260402"
    assert current["A"]["valid_to"] is None and current["A"]["checked_through"] is None
    assert [(step["effective_date"], step["kind"], step["notice"]) for step in current["A"]["history"]] == [
        ("20060109", "최초 수록", "2006-1"), ("20141201", "전부개정 문구 시행", "2014-238"),
        ("20260402", "변경", "2026-88")]
    assert current["A"]["earlier_unknown"] is False and current["B"]["earlier_unknown"]
    assert current["A"]["intervals"] == [["20060109", None]]
    assert current["B"]["intervals"] == [["20141201", "20251201"], ["20251201", None, "종료"]]
    assert current["C"]["earlier_unknown"] is False
    assert [step["kind"] for step in current["C"]["history"]] == ["전부개정 문구 시행"]
    assert current["B"]["notice"] == "2014-238"
    assert (current["B"]["valid_from"], current["B"]["valid_to"]) == ("20141201", "20251201")
    assert current["D"]["deleted_only"] and current["D"]["notice"] == "2025-256"
    assert (current["D"]["valid_from"], current["D"]["valid_to"]) == (None, "20251201")
    assert [(step["effective_date"], step["kind"]) for step in current["D"]["history"]] == [("20251201", "삭제")]
    assert "D" not in notice_history(tmp_path, origins, "20251130")
    earlier = notice_history(tmp_path, origins, "20200101")
    assert earlier["A"]["notice"] == "2014-238" and len(earlier["A"]["history"]) == 2
    assert notice_history(tmp_path / "missing", origins, "20261208") is None
    (tmp_path / "items").mkdir()
    (tmp_path / "items" / "hira_onc.reconciliation.jsonl").write_text(
        json.dumps({"id": "4", "valid_from": "20251201", "unresolved_notice_scope": []}), encoding="utf-8")
    assert notice_history(tmp_path, origins, "20261208")["A"]["checked_through"] is None
    (tmp_path / "raw_hira").mkdir()
    (tmp_path / "raw_hira" / "onc.json").write_text(
        json.dumps([{"id": "4", "notice_no": "2025-256", "effective_dates": ["20251201"]}]), encoding="utf-8")
    assert notice_history(tmp_path, origins, "20261208")["A"]["checked_through"] is None
    (tmp_path / "collection.json").write_text(json.dumps({"last_success_date": "20261130"}), encoding="utf-8")
    assert notice_history(tmp_path, origins, "20261208")["A"]["checked_through"] == "20261129"
    (tmp_path / "raw_hira" / "listings.json").write_text(json.dumps({"onc_board_checked_on": "20261130"}),
                                                         encoding="utf-8")
    assert notice_history(tmp_path, origins, "20261208")["A"]["checked_through"] == "20261130"
    assert notice_history(tmp_path, origins, "20261120")["A"]["checked_through"] == "20261120"
    (tmp_path / "raw_hira" / "listings.json").write_text(json.dumps({"onc_board_checked_on": "20261127"}),
                                                         encoding="utf-8")
    assert notice_history(tmp_path, origins, "20261208")["A"]["checked_through"] == "20261127"


def test_restated_wording_keeps_the_earlier_notice_and_a_deletion_names_the_deleting_notice(tmp_path):
    value = synthetic_ledger()
    value["editions"].append(edition(5, "2026-100", "20260601", [
        event("5", "A", "change", 6, patch=[
            {"name": "text_sha256", "value": text_digest("A4"), "evidence": locator("5", 6)},
            {"name": "wording", "value": "restated", "evidence": locator("5", 7)}])]))
    for item in value["editions"][2]["events"]:
        if item["id"] == "3:D:listed":
            item["patch"].append({"name": "deleted_by", "value": "2014-238", "evidence": locator("3", 8)})
    ledger_from_json(**value)
    write_ledger(tmp_path, value)
    origins = {(BOARD.format(number), DIGEST, None) for number in range(1, 6)}
    current = notice_history(tmp_path, origins, "20261208")
    assert (current["A"]["notice"], current["A"]["valid_from"]) == ("2026-88", "20260402")
    assert [(step["effective_date"], step["kind"], step["notice"]) for step in current["A"]["history"]][-1] == (
        "20260601", "문구 재수록", "2026-100")
    assert [step["notice"] for step in notice_steps(dated_record(current["A"]))] == ["2006-1", "2014-238", "2026-88"]
    assert [(step["effective_date"], step["kind"], step["notice"], step["url"])
            for step in current["D"]["history"]] == [("20251201", "삭제", "2014-238", BOARD.format(2))]


def test_first_listing_date_must_be_the_cited_notice_date_and_proved_deletions_must_stay(tmp_path):
    value = synthetic_ledger()
    write_ledger(tmp_path, value)
    (tmp_path / "items").mkdir()
    deletion = {"item_id": "B", "action": "삭제", "valid_from": "20251201"}
    (tmp_path / "items" / "hira_onc.jsonl").write_text(json.dumps(deletion, ensure_ascii=False), encoding="utf-8")
    origins = {(BOARD.format(number), DIGEST, None) for number in range(1, 5)}
    assert notice_history(tmp_path, origins, "20261208")["B"]["valid_to"] == "20251201"
    early = synthetic_ledger()
    early["editions"][1]["events"][0]["first_listing"]["date"] = "20060108"
    write_ledger(tmp_path, early)
    with pytest.raises(ValueError, match="최초 수록일"):
        notice_history(tmp_path, origins, "20261208")
    (tmp_path / "raw_hira").mkdir()
    (tmp_path / "raw_hira" / "onc.json").write_text(json.dumps([{"id": "1", "effective_dates": ["20060110"]}]),
                                                    encoding="utf-8")
    write_ledger(tmp_path, value)
    with pytest.raises(ValueError, match="최초 수록일"):
        notice_history(tmp_path, origins, "20261208")
    (tmp_path / "raw_hira" / "onc.json").unlink()
    kept = synthetic_ledger()
    kept["editions"][2]["events"] = [event for event in kept["editions"][2]["events"]
                                     if event["key"]["value"] != "B"]
    write_ledger(tmp_path, kept)
    with pytest.raises(ValueError, match="삭제가 없습니다"):
        notice_history(tmp_path, origins, "20261208")


def test_lookup_uses_the_same_collected_and_reconciled_horizon_as_the_site(tmp_path):
    import subprocess
    import sys

    write_ledger(tmp_path, synthetic_ledger())
    (tmp_path / "items").mkdir()
    (tmp_path / "raw_hira").mkdir()
    (tmp_path / "items" / "hira_onc.reconciliation.jsonl").write_text(
        json.dumps({"id": "4", "valid_from": "20251201", "unresolved_notice_scope": []}), encoding="utf-8")
    (tmp_path / "raw_hira" / "onc.json").write_text(
        json.dumps([{"id": "4", "notice_no": "2025-256", "effective_dates": ["20251201"]}]), encoding="utf-8")
    (tmp_path / "collection.json").write_text(json.dumps({"last_success_date": "20261201"}), encoding="utf-8")
    assert proof_horizon(tmp_path, "20261201") == ("20261130", {})
    (tmp_path / "raw_hira" / "listings.json").write_text(json.dumps({"onc_board_checked_on": "20261130"}),
                                                         encoding="utf-8")
    assert proof_horizon(tmp_path, "20261201") == ("20261130", {})

    def lookup(day, item="A"):
        command = [sys.executable, "-m", "drug_criteria.cli.hira_onc_notices", "lookup", item, "--as-of", day,
                   "--ledger", str(tmp_path / "ledgers" / "hira_onc_notices.json"), "--data", str(tmp_path)]
        return json.loads(subprocess.run(command, check=True, capture_output=True, text=True).stdout)

    assert [row["status"] for row in lookup("20261130")] == ["active"]
    assert [row["status"] for row in lookup("20261201")] == ["해당일 확인 불가"]
    assert [(row["status"], row["notice"]) for row in lookup("20100101")] == [("active", "2006-1")]
    assert [row["status"] for row in lookup("20251130", "D")] == ["해당일 확인 불가"]
    assert [(row["status"], row["notice"]) for row in lookup("20251201", "D")] == [("ended", "2025-256")]
    assert [row["status"] for row in lookup("20261130", "D")] == ["ended"]
    assert [row["status"] for row in lookup("20261201", "D")] == ["해당일 확인 불가"]
    gapped = synthetic_ledger()
    for edition in gapped["editions"]:
        for item in edition["events"]:
            if item["key"]["value"] == "A" and item.get("first_listing"):
                item["first_listing"]["until"] = "20120501"
    write_ledger(tmp_path, gapped)
    assert [(row["status"], row["notice"]) for row in lookup("20100101")] == [("active", "2006-1")]
    assert [row["status"] for row in lookup("20131001")] == ["해당일 확인 불가"]
    assert [row["status"] for row in lookup("20141201")] == ["active"]


def test_ledger_renditions_keep_every_part_and_one_format_per_part():
    from drug_criteria.sources.hira.onc import ledger_renditions

    files = [{"role": "full", "hint": "pdf", "ordinal": "1", "name": "공고전문__20250101", "url": "a"},
             {"role": "full", "hint": "hwp", "ordinal": "2", "name": "공고전문_20250101", "url": "b"},
             {"role": "amendment", "hint": "hwp", "ordinal": "3", "name": "주요공고개정내역", "url": "c"}]
    assert ledger_renditions(files) == ["b"]
    parts = [{"role": "full", "hint": "hwp", "ordinal": str(number), "name": f"공고전문내용-{part}", "url": str(part)}
             for number, part in ((897, 3), (899, 1), (900, 2))]
    assert ledger_renditions(parts) == ["1", "2", "3"]


def test_reconciled_through_stops_before_first_notice_with_unresolved_scope(tmp_path):
    path = tmp_path / "hira_onc.reconciliation.jsonl"
    (tmp_path / "hira_onc.jsonl").write_text(json.dumps({"item_id": "A", "text": "ruxolitinib fedratinib",
                                                         "action": "baseline", "valid_from": "20251001"}),
                                             encoding="utf-8")
    family = {"scope_id": "2/1", "action": "변경", "coverage": {"kind": "tumor_family"}, "intersecting_ids": ["A"]}
    rows = [{"id": "1", "valid_from": "20260101", "unresolved_notice_scope": [
                {"scope_id": "1/1", "action": "변경", "coverage": {"kind": "general_principles"}}],
             "published_unapplied": [{"action": "변경", "scope_ids": ["1/1"]}]},
            {"id": "2", "valid_from": "20260201", "unresolved_notice_scope": [{**family, "regimen": "imatinib"}]},
            {"id": "3", "valid_from": "20261001", "unresolved_notice_scope": []}]
    path.write_text("\n".join(map(json.dumps, rows)), encoding="utf-8")
    assert reconciled_through(path, "20261208") == "20260131"
    assert reconciled_through(path, "20251231") == "20251231"
    rows[1]["unresolved_notice_scope"] = [{**family, "regimen": "fedratinib\n ∙ 투여대상: 성인<추 가>"}]
    path.write_text("\n".join(map(json.dumps, rows)), encoding="utf-8")
    assert reconciled_through(path, "20261208") == "20261208"
    board = [("0", "2025-210", ["20251001"]), ("1", "2026-1", ["20260101"]), ("2", "2026-2", ["20260201"]),
             ("3", "2026-3", ["20261001"])]
    assert reconciled_through(path, "20261208", board) == "20261208"
    assert reconciled_through(path, "20261208", [*board, ("4", "2026-4", ["20261101"])]) == "20261031"
    assert reconciled_through(path, "20261208", [*board, ("5", "2025-209", ["20251001"])]) == "20250930"
    assert reconciled_through(path, "20261208", [*board, ("6", "2025-200", ["20250901", "20261101"])]) == "20261031"
    staged = [*board[:3], ("3", "2026-3", ["20261001", "20261201"])]
    assert reconciled_through(path, "20261208", staged) == "20261130"
    assert reconciled_through(path, "20261208", None) is None
    rows[2]["published_unapplied"] = [{"action": "삭제", "count": 1, "unit": "regimens"}]
    path.write_text("\n".join(map(json.dumps, rows)), encoding="utf-8")
    assert reconciled_through(path, "20261208") == "20260930"
    assert reconciled_through(tmp_path / "missing.jsonl", "20261208") is None


def test_scope_rows_name_the_rows_each_amendment_touches():
    from drug_criteria.contracts.onc_scope import REVIEWED_NOTES, item_caps, notice_resolution, resolved_ref, scope_rows

    texts = {"A": "ruxolitinib\n∙ 투여대상: 골수섬유증\nfedratinib\n∙ 투여대상: 성인", "B": "imatinib",
             "C": "LHRH agonist ± bicalutamide"}
    note = "※ 호르몬 감수성 전립선암에 ‘LHRH agonist + antiandrogen’ 병용 투여 시 3~6개월 간격으로 반응평가<추 가>"
    assert scope_rows({"coverage": {"kind": "general_principles"}}, texts) == ("outside_rows", ())
    assert scope_rows({"coverage": {"kind": "supportive_care"}}, texts) == ("outside_rows", ())
    assert scope_rows({"action": "신설", "coverage": {"kind": "prospective_addition"}}, texts) == ("addition", ())
    keyed = {"action": "신설", "coverage": {"kind": "prospective_addition"}, "heading": "39. 기타 암",
             "headers": ["연번", "대상질환", "항암요법"]}
    diseases = {"Ⅰ/39/11": "대상질환: 진성 적혈구증가증\n항암요법: ropeginterferon alfa-2b",
                "Ⅰ/39/16": "대상질환: 골수증식성질환\n항암요법: ruxolitinib", "Ⅰ/40/1": "대상질환: 아밀로이드증"}
    assert scope_rows({**keyed, "disease": "진성적혈구증가증"}, diseases) == ("addition", ())
    assert scope_rows({**keyed, "disease": "아밀로이드증"}, diseases) == ("addition", ())
    assert scope_rows({**keyed, "disease": ""}, diseases) is None
    assert scope_rows({**keyed, "heading": "기타", "disease": "아밀로이드증"}, diseases) is None
    assert scope_rows({"coverage": {"kind": "direct_ids"}, "affected_ids": ["B"]}, texts) == ("rows", ("B",))
    assert scope_rows({"coverage": {"kind": "direct_ids"}, "affected_ids": ["Z"]}, texts) is None
    family = {"coverage": {"kind": "tumor_family"}, "intersecting_ids": ["A", "B", "C"]}
    assert scope_rows({**family, "regimen": "fedratinib\n ∙ 투여대상: 성인<추 가>"}, texts) == ("rows", ("A",))
    assert scope_rows({**family, "regimen": "nivolumab"}, texts) is None
    assert scope_rows({**family, "scope_id": "9/1", "source_text": note}, texts) is None
    prostate = {"coverage": {"kind": "tumor_family"}, "scope_id": "45653/4", "source_text": note,
                "intersecting_ids": [f"Ⅰ/15/{number}" for number in range(1, 16)]}
    rows = {f"Ⅰ/15/{number}": "" for number in range(1, 16)}
    assert scope_rows(prostate, rows) == ("rows", tuple(sorted(set(rows) - set(REVIEWED_NOTES["45653/4"]["outside"]))))
    assert "Ⅰ/15/15" in scope_rows(prostate, rows)[1] and "Ⅰ/15/13" not in scope_rows(prostate, rows)[1]
    assert scope_rows({**prostate, "intersecting_ids": ["Ⅰ/15/1"]}, rows) is None
    assert scope_rows({"coverage": {"kind": "chapter"}}, texts) is None
    complete, resolved = notice_resolution({"unresolved_notice_scope": [
        {**family, "scope_id": "9/2", "action": "변경", "effective": "20260501", "regimen": "fedratinib"}]}, texts)
    assert complete and resolved_ref({"scope_id": "9/2"}, resolved)
    record = {"valid_from": "20260501", "unresolved_notice_scope": [
        {**family, "scope_id": "9/2", "action": "변경", "effective": "20260501", "regimen": "fedratinib"}]}
    assert item_caps([record], resolved, texts) == {"A": "20260430"}
    split = {"A": "연번: 16\n대상질환: 골수증식성질환\n항암요법: ruxolitinib\n∙ 투여대상: 골수섬유증\n"
                  "fedratinib\n∙ 투여대상: 성인"}
    from drug_criteria.contracts.onc_titles import item_parts
    caps = item_caps([record], notice_resolution(record, split)[1], split, item_parts)
    (key, cap), = caps.items()
    assert key.startswith("A+") and cap == "20260430"
    added = {**keyed, "scope_id": "9/3", "disease": "진성적혈구증가증", "serial": "11", "effective": "20260501",
             "regimen": "ruxolitinib"}
    assert item_caps([{"valid_from": "20260501", "unresolved_notice_scope": [added]}],
                     {"9/3": scope_rows(added, diseases)}, diseases) == {}
    added = {"action": "신설", "coverage": {"kind": "prospective_addition"}, "heading": "40. 기타"}
    counted = {"valid_from": "20260401", "published_minus_applied": {"신설": 2, "변경": None},
               "unresolved_notice_scope": [{**added, "scope_id": "8/1"}, {**added, "scope_id": "8/2"}]}
    serials = [{**added, "scope_id": "8/1", "serial": "53", "regimen": "quizartinib + cytarabine + daunorubicin"},
               {**added, "scope_id": "8/2", "serial": "54", "regimen": "quizartinib + cytarabine + idarubicin"}]
    counted = {**counted, "unresolved_notice_scope": serials}
    assert notice_resolution(counted, texts)[0]
    assert not notice_resolution({**counted, "unresolved_notice_scope": serials[:1]}, texts)[0]
    assert not notice_resolution({**counted, "unresolved_notice_scope": []}, texts)[0]
    with pytest.raises(ValueError, match="같은 요법 범위"):
        notice_resolution({**counted, "unresolved_notice_scope": [serials[0], {**serials[0], "scope_id": "8/2"}]},
                          texts)
    with pytest.raises(ValueError, match="범위 ID"):
        notice_resolution({**counted, "unresolved_notice_scope": [serials[0], {**serials[1], "scope_id": "8/1"}]},
                          texts)


def test_a_new_lettered_subrow_marked_added_becomes_its_own_dated_record():
    from drug_criteria.contracts.onc_scope import additions, scope_rows, subrow_addition

    texts = {"Ⅰ/35/x/15": "연번: 15\n항암요법: blinatumomab\n투여대상: 가. 재발\n나. 불응\n다. 미세잔존\n라. 소아"}
    scope = {"scope_id": "45660/9", "action": "변경", "coverage": {"kind": "direct_ids"},
             "affected_ids": ["Ⅰ/35/x/15"], "serial": "15", "regimen": "blinatumomab", "effective": "20260901",
             "locator": {"table": 5, "row": 5},
             "fields": ["15", "blinatumomab", "마. 미세잔존질환 음성인 경우\n<추가>", "1차\n<추가>", "관해공고요법\n<추가>"]}
    assert subrow_addition(scope, texts) and scope_rows(scope, texts) == ("addition", ())
    (key, added), = additions([{"id": "45660", "valid_from": "20260901", "unresolved_notice_scope": [scope]}],
                              texts).items()
    assert key.startswith("Ⅰ/35/x/15+마") and added["sibling"] == "Ⅰ/35/x/15" and added["title"] == "blinatumomab"
    changed = {**scope, "fields": ["15", "blinatumomab", "가. <추가> 조건", "1차"]}
    assert not subrow_addition(changed, texts) and scope_rows(changed, texts) == ("rows", ("Ⅰ/35/x/15",))
    existing = {**scope, "fields": ["15", "blinatumomab", "라. 소아\n<추가>", "1차\n<추가>"]}
    assert not subrow_addition(existing, texts)


def test_additions_take_the_regimen_name_and_a_stable_key():
    from drug_criteria.contracts.onc_scope import additions

    scope = {"scope_id": "45653/2", "action": "신설", "coverage": {"kind": "prospective_addition"},
             "heading": "40. 기타 항암제 병용요법", "serial": "53", "effective": "20260401", "locator": {},
             "regimen": "quizartinib(비급여) + cytarabine \n+ daunorubicin", "fields": ["53", "급성골수성백혈병"]}
    found = additions([{"id": "45653", "valid_from": "20260401", "unresolved_notice_scope": [scope]}],
                      {"Ⅰ/40/1": "", "Ⅰ/39/1": ""})
    (key, added), = found.items()
    assert key.startswith("Ⅰ/40/53+") and added["title"] == "quizartinib(비급여) + cytarabine + daunorubicin"
    assert added["sibling"] == "Ⅰ/40/1" and added["effective"] == "20260401"
    other = {**scope, "regimen": "quizartinib(비급여) + cytarabine \n+ idarubicin", "serial": "54"}
    keys = additions([{"id": "45653", "valid_from": "20260401", "unresolved_notice_scope": [scope, other]}], {})
    assert len(set(keys)) == 2
    with pytest.raises(ValueError, match="식별자가 겹칩니다"):
        additions([{"id": "45653", "valid_from": "20260401",
                    "unresolved_notice_scope": [scope, {**scope, "scope_id": "45653/3"}]}], {})


def test_proved_intervals_keep_earlier_wording_and_deletion_gaps():
    from drug_criteria.contracts.coverage_dates import member_state

    assert intervals([("20260101", "new"), ("20260402", "change")]) == [["20260101", None]]
    assert intervals([("20250101", "new"), ("20250601", "delete"), ("20260101", "new")]) == [
        ["20250101", "20250601"], ["20250601", "20260101", "종료"], ["20260101", None]]
    assert intervals([("20060109", "new"), ("20120501", "gap"), ("20141201", "new")]) == [
        ["20060109", "20120501"], ["20141201", None]]
    assert intervals([("20210501", "delete"), ("20210607", "new")]) == [
        ["20210501", "20210607", "종료"], ["20210607", None]]
    member = {"kind": "operative", "valid_from": "20260402", "valid_to": None, "unverified_from": None,
              "proof": [{"checked_through": "20261208"}], "intervals": [["20260101", None]]}
    assert member_state(member, "20251231") == "시행 전"
    assert member_state(member, "20260101") == "시행 중"
    assert member_state(member, "20261209") == "해당일 확인 불가"
    assert member_state({**member, "earlier_unknown": True}, "20251231") == "해당일 확인 불가"
    gap = {**member, "intervals": [["20250101", "20250601"], ["20250601", "20260101", "종료"], ["20260101", None]]}
    assert member_state(gap, "20250701") == "종료" and member_state(gap, "20250531") == "시행 중"
    unread = {**member, "intervals": [["20060109", "20120501"], ["20141201", None]]}
    assert member_state(unread, "20060109") == "시행 중"
    assert member_state(unread, "20120501") == member_state(unread, "20131001") == "해당일 확인 불가"
    assert member_state(unread, "20141201") == "시행 중"
    assert member_state({**member, "proof": [{"checked_through": "20260331"}]}, "20260401") == "해당일 확인 불가"
    ended = {**member, "intervals": [["20250605", "20261101"], ["20261101", None, "종료"]],
             "proof": [{"checked_through": "20261207"}]}
    assert member_state(ended, "20261101") == "종료" and member_state(ended, "20261207") == "종료"
    assert member_state(ended, "20261208") == "해당일 확인 불가"
    deletion = {"kind": "deletion", "valid_from": "20260101", "valid_to": None, "unverified_from": None,
                "proof": [{"checked_through": "20261207"}]}
    assert member_state(deletion, "20261207") == "종료" and member_state(deletion, "20261208") == "해당일 확인 불가"
    assert member_state({**deletion, "proof": []}, "20261208") == "해당일 확인 불가"


def test_public_titles_are_drug_names_or_a_regimen_acronym():
    from drug_criteria.contracts.onc_titles import (
        disambiguate, dropped_words, item_parts, public_title_unknown, regimen_title, title_unknown,
    )

    cases = {
        "imatinib ∙ 투여대상: ① 성인의 PDGFR-beta 양성인 골수형성이상증후군 (MDS) ∙ 투여단계 : 2차 이상": "imatinib",
        "VAIA - 1주: ifosfamide + doxorubicin + vincristine - 4주: ifosfamide + dactinomycin + vincristine": "VAIA",
        "etoposide(IV, PO) (재발된 뇌의 악성 신생물)": "etoposide",
        "cisplatin (복막암에는 intraperitoneal cisplatin instillation 요법)": "cisplatin",
        "daratumumab 피하주사 + bortezomib + cyclophospha mide + dexamethasone": (
            "daratumumab + bortezomib + cyclophosphamide + dexamethasone"),
        "polatuzumab vedotin(비급여) + rituximab + cyclophospha mide + doxorubicin + prednisone": (
            "polatuzumab vedotin + rituximab + cyclophosphamide + doxorubicin + prednisone"),
        "cytarabine + carboplatin + etoposide (2차 이상으로 사용 시 요양급여 인정)": "cytarabine + carboplatin + etoposide",
        "carmustine(비급여) + cisplatin (제2011-106호: 2011.10.1)": "carmustine + cisplatin",
        "SWOG protocol(A-B alternating) - A : doxorubicin + cisplatin - B : doxorubicin + ifosfamide": "SWOG",
        "abiraterone acetate+ prednisolone주3 abiraterone acetate + prednisolone주3": "abiraterone acetate + prednisolone",
        "methotrexate + methotrexate(PO) + vincristine": "methotrexate + vincristine",
        "‘ifosfamide + carboplatin’ 또는 ‘ifosfamide + cisplatin’": "ifosfamide + carboplatin / ifosfamide + cisplatin",
        "liposomal doxorubicin(50/100)": "doxorubicin",
        "AC(doxorubicin+cyclophosphamide) → paclitaxel": "(doxorubicin + cyclophosphamide) → paclitaxel",
    }
    for printed, title in cases.items():
        assert regimen_title(printed) == title, printed
        assert not title_unknown(title) and not dropped_words(printed, title), printed
    assert title_unknown("imatinib 투여대상") and title_unknown("etoposide (재발된 뇌의 악성 신생물)")
    assert dropped_words("newdrugmab + cisplatin", "cisplatin") == ["newdrugmab"]
    from drug_criteria.verify.series import checked_title
    with pytest.raises(ValueError, match="약제명으로 확정하지"):
        checked_title("newdrugmab + cisplatin")
    rows = [{"item_id": "Ⅰ/39/３", "path": ["Ⅰ", "x", "39"], "title": "cisplatin"},
            {"item_id": "Ⅰ/39/５", "path": ["Ⅰ", "x", "39"], "title": "cisplatin"},
            {"item_id": "Ⅰ/8/1", "path": ["Ⅰ", "x", "8"], "title": "cisplatin"}]
    disambiguate(rows)
    assert [row["title"] for row in rows] == ["cisplatin (39/３)", "cisplatin (39/５)", "cisplatin"]
    assert not public_title_unknown(rows[0]["title"])
    text = ("연번: 16\n대상질환: 골수증식성질환\n항암요법: ruxolitinib\n∙ 투여대상: 골수섬유증\n"
            "※ 반응평가\nfedratinib\n∙ 투여대상: 성인")
    parts = item_parts("Ⅰ/39/16", text)
    assert [(key == "Ⅰ/39/16", title) for key, _, title in parts] == [(True, "ruxolitinib"), (False, "fedratinib")]
    numbered = "연번: 5\n항암요법: 1) cisplatin\n2) etoposide (IV, PO)\n3) vinblastine"
    assert [title for _, _, title in item_parts("Ⅰ/39/５", numbered)] == ["cisplatin", "etoposide", "vinblastine"]
    from drug_criteria.verify.coverage import book_metadata_texts
    old = "imatinib ∙ 투여대상: ① 성인의 PDGFR-beta 양성인 골수형성이상증후군 (MDS)"
    with pytest.raises(ValueError, match="약제명 밖의 문구"):
        list(book_metadata_texts({"k": ({"series": "hira_onc", "title": old, "class_header": "", "page_path": "p",
                                        "key": "hira_onc:Ⅰ/39/14", "series_label": "HIRA 항암요법"}, "")}))
    assert list(book_metadata_texts({"k": ({"series": "hira_onc", "title": "항암요법의 투여기준", "class_header": "",
                                           "page_path": "p", "key": "hira_onc:0f3a", "series_label": "HIRA 항암요법"},
                                          "")}))[0] == "항암요법의 투여기준"


def test_every_ledger_regimen_reads_as_drug_names_without_dropping_a_word():
    if not ITEMS.is_file():
        pytest.skip("항암요법 L1 원장 없음")
    from drug_criteria.contracts.onc_titles import item_parts, regimen_field, regimen_head
    from drug_criteria.verify.series import checked_title

    latest = {}
    for line in ITEMS.read_text(encoding="utf-8").splitlines():
        row = json.loads(line)
        latest[row["item_id"]] = row
    titles, split = {}, 0
    for item, row in latest.items():
        head = regimen_head(regimen_field(row["text"]))
        if not head.strip():
            continue
        parts = item_parts(item, row["text"])
        split += bool(parts)
        for key, part, _ in parts or [(item, head, None)]:
            titles[key] = checked_title(part)
    assert titles["Ⅰ/22/17"] == "VAIA" and titles["Ⅰ/20/13"] == "etoposide" and titles["Ⅰ/39/３"] == "cisplatin"
    assert titles["Ⅰ/39/16"] == "ruxolitinib" and "fedratinib" in titles.values()
    assert split == 7


def test_dropped_words_hold_no_ingredient_name_and_a_dropped_drug_fails_the_title(monkeypatch):
    import json as module_json
    from drug_criteria.contracts import onc_titles
    from drug_criteria.verify import series

    data = module_json.loads(onc_titles.NAMES_PATH.read_text(encoding="utf-8"))
    ingredients = {onc_titles.name_key(name) for group in ("mfds", "hira") for name in data[group]}
    assert not {onc_titles.name_key(word) for word in onc_titles.DROPPED_WORDS} & ingredients
    head = "methotrexate + thiotepa + cytarabine"
    assert series.checked_title(head) == head
    assert series.checked_title("triethylenethiophosphoramide (thiotepa)") == "triethylenethiophosphoramide"
    original = series.regimen_title
    monkeypatch.setattr(series, "regimen_title", lambda text: " + ".join(
        piece for piece in original(text).split(" + ") if piece != "thiotepa"))
    with pytest.raises(ValueError, match="thiotepa"):
        series.checked_title(head)
    assert onc_titles.dropped_words(head, "Methotrexate") == ["thiotepa", "cytarabine"]
    monkeypatch.setattr(series, "regimen_title", lambda text: "Methotrexate")
    with pytest.raises(ValueError, match="thiotepa"):
        series.checked_title(head)
    assert onc_titles.dropped_words("vincristine + doxorubicin + ifosfamide + actinomycin D", "VAIA") == []


def test_title_vocabulary_regenerates_from_mfds_ingredient_names():
    from drug_criteria.contracts.onc_titles import base_names, mfds_title_names

    assert "lanreotide" in base_names("Lanreotide Acetate") and "imatinib" in base_names("Imatinib Mesylate")
    assert mfds_title_names(["Gimeracil·Oteracil Potassium·Tegafur", "01"]) == [
        "gimeracil", "oteracil", "oteracil potassium", "tegafur"]


def test_replacement_sentences_give_disposition_and_successor_by_disease():
    from drug_criteria.l1.hira_onc_notices import REPLACED, REPLACED_PAIR, QUOTED, drug_set

    text = ("○ 비소세포폐암에 ‘Tislelizumab + Pemetrexed + Platinum’, ‘Tislelizumab + Paclitaxel + Carboplatin’ 병용요법, "
            "위암에 ‘Zolbetuximab + Capecitabine + Oxaliplatin’ 병용요법이 급여기준으로 신설됨에 따라, 투여 대상이 동일하여 "
            "중복되는 기존 요법을 삭제함.")
    sentence, = REPLACED.finditer(text)
    pairs = [(disease, regimen) for disease, quoted in REPLACED_PAIR.findall(sentence.group(1))
             for regimen in QUOTED.findall(quoted)]
    assert [disease for disease, _ in pairs] == ["비소세포폐암", "비소세포폐암", "위암"]
    assert drug_set("zolbetuximab (비급여) + capecitabine + oxaliplatin") == drug_set(pairs[2][1])
    assert drug_set("pembrolizumab주1 + fluorouracil + cisplatin") == drug_set("Pembrolizumab + 5-FU + Cisplatin")
    assert drug_set("olaparib(tablet) + bevacizumab주3") != drug_set(
        "bevacizumab + paclitaxel + carboplatin → bevacizumab + olaparib")


def test_disposition_successor_is_part_of_the_contract():
    from drug_criteria.contracts.ledger import Disposition, Locator

    locator = Locator("1", 1, "a" * 64, "table-12", 1, column=2)
    assert Disposition("급여 전환", locator, "Ⅰ/3/1").successor == "Ⅰ/3/1"
    with pytest.raises(ValueError):
        Disposition("급여 전환", locator, "")


FORMATTING_PAIRS = {
    "row_break": ([[("항암요법", "a+b"), ("투여대상", "가.x")], [("투여대상", "나.y")]],
                  [[("항암요법", "a+b"), ("투여대상", "가.x나.y")]]),
    "field_label": ([[("항암요법", "a"), ("투여대상", "2차이상")]], [[("항암요법", "a"), ("투여단계", "2차이상")]]),
    "footnote_mark": ([[("항암요법", "a주1+b")]], [[("항암요법", "a+b")]]),
    "reference_mark": ([[("투여대상", "x※y")]], [[("투여대상", "xy")]]),
    "quotes": ([[("투여대상", "“x”")]], [[("투여대상", "‘x’")]]),
    "punctuation": ([[("투여대상", "x,y.")]], [[("투여대상", "xy")]]),
}


@pytest.mark.parametrize("rule", sorted(FORMATTING_PAIRS))
def test_each_formatting_rule_is_needed_for_its_own_difference(rule):
    from drug_criteria.parsing.hira_onc_notices import FORMATTING_RULES, formatting_key

    left, right = (tuple(tuple(row) for row in side) for side in FORMATTING_PAIRS[rule])
    assert formatting_key(left, frozenset()) != formatting_key(right, frozenset())
    assert formatting_key(left) == formatting_key(right)
    assert formatting_key(left, FORMATTING_RULES - {rule}) != formatting_key(right, FORMATTING_RULES - {rule})


def test_formatting_rules_keep_numbers_dosing_and_extra_columns_apart():
    from drug_criteria.parsing.hira_onc_notices import formatting_key

    pairs = [([("투여대상", "1.5mg")], [("투여대상", "15mg")]), ([("투여대상", "주1회")], [("투여대상", "회")]),
             ([("항암요법", "a"), ("투여요법", "p")], [("항암요법", "a")]),
             ([("투여대상", "-")], []), ([("투여대상", "진행성")], [("투여대상", "전이성")]),
             ([("투여대상", "재발성"), ("투여단계", "2차이상")], [("투여대상", "재발성2차이상")])]
    for left, right in pairs:
        assert formatting_key((tuple(left),)) != formatting_key((tuple(right),))


def test_notice_history_rejects_attachments_missing_from_collected_board_files(tmp_path):
    write_ledger(tmp_path, synthetic_ledger())
    origins = {(BOARD.format(number), DIGEST, None) for number in range(1, 4)}
    with pytest.raises(ValueError, match="2026-88"):
        notice_history(tmp_path, origins, "20261208")


def book_row():
    return {"item_id": "A", "valid_from": None, "valid_to": None,
            "source": {"notice_no": None, "start_unknown": True, "end_unknown": True, "baseline_date": "20251001"}}


def record(row):
    source = row["source"]
    return {"effective_date": row["valid_from"] or "", "notice_number": source["notice_no"] or "",
            "series": "hira_onc", "notice_label": "공고", "valid_to": row["valid_to"] or "",
            **{name: source[name] for name in ("baseline_date", "notice_url", "notice_history", "date_note",
                                                "end_unknown", "notice_deleted") if name in source}}


def test_book_rows_show_notice_date_or_unproved_note_instead_of_unknown_start():
    dated, undated = book_row(), book_row()
    history = [{"effective_date": "20060109", "notice": "2006-1", "url": BOARD.format(1), "kind": "최초 수록"},
               {"effective_date": "20141201", "notice": "2014-238", "url": BOARD.format(2), "kind": "문구 시행"}]
    apply_notice_dates(dated, {"notice": "2014-238", "url": BOARD.format(2), "valid_from": "20141201",
                               "valid_to": None, "history": history, "checked_through": "20260131",
                               "earlier_unknown": True})
    apply_notice_dates(undated, None)
    assert "start_unknown" not in dated["source"] and dated["source"]["notice_no"] == "2014-238"
    assert notice_member({**record(dated), "notice_checked_through": "20260131"}) == {
        "kind": "operative", "valid_from": "20141201", "valid_to": None, "unverified_from": None,
        "proof": [{"checked_through": "20260131"}], "notice_label": "공고",
        "steps": [{"effective_date": "20060109", "notice": "2006-1", "url": BOARD.format(1)},
                  {"effective_date": "20141201", "notice": "2014-238", "url": BOARD.format(2)}]}
    assert notice_member(record(undated)) is None
    member = notice_member({**record(dated), "notice_checked_through": "20260131", "notice_earlier_unknown": True})
    assert member_state(member, "20100101") == "해당일 확인 불가"
    assert member_state(member, "20200101") == "시행 중"
    assert member_state(member, "20260301") == "해당일 확인 불가"
    assert member_state({**member, "earlier_unknown": False}, "20100101") == "시행 전"
    assert series_revision_date(record(dated), label) == "2014.12.1. 시행"
    assert notice_history_lines(record(dated), label) == [
        "2006.1.9. 최초 수록 · 공고 제2006-1호", "2014.12.1. 문구 시행 · 공고 제2014-238호"]
    assert series_revision_date(record(undated), label) == "2025.10.1. 기준 수록 · 해당일 확인 불가"
    assert UNPROVED_NOTE in series_evidence(record(undated), label)
    assert "시행일 미상" not in series_revision_date(record(undated), label)


def test_deletion_only_rows_show_the_deleting_notice_and_end_on_its_date():
    row = book_row()
    apply_notice_dates(row, {"notice": "2025-256", "url": BOARD.format(3), "valid_from": None,
                             "valid_to": "20251201", "checked_through": "20260131", "earlier_unknown": True,
                             "deleted_only": True,
                             "history": [{"effective_date": "20251201", "notice": "2025-256",
                                          "url": BOARD.format(3), "kind": "삭제"}]})
    assert row["source"]["start_unknown"] and row["source"]["notice_deleted"] == "20251201"
    assert row["source"]["end_unknown"] is False
    assert series_revision_date(record(row), label) == "2025.12.1. 삭제"
    member = notice_member({**record(row), "notice_checked_through": row["source"]["notice_checked_through"]})
    assert member["kind"] == "deletion"
    assert member_state(member, "20251130") == "해당일 확인 불가"
    assert member_state(member, "20251201") == "종료"


def test_post_booklet_regimens_become_link_rows_and_same_names_keep_their_row_keys():
    from drug_criteria.contracts.onc_titles import disambiguate
    from drug_criteria.verify.series import notice_rows, series_document

    path = ["Ⅰ. 항암요법", "주요 암종별 항암요법", "40. 기타 항암제 병용요법"]
    latest = {
        "Ⅰ/40/51-x": {"title": "cisplatin + etoposide", "path": path},
        "Ⅰ/40/52-x": {"title": "cisplatin + etoposide", "path": path},
        "Ⅰ/40/60": {"title": "imatinib주2 ∙ 투여대상: 조건 ∙ 투여단계: 2차 이상", "path": path},
        "Ⅰ/1/1": {"title": "booklet", "path": path},
    }
    step = {"effective_date": "20260402", "notice": "2026-88", "url": BOARD.format(4), "kind": "문구 시행"}
    notice = {"notice": "2026-88", "url": BOARD.format(4), "valid_from": "20260402", "valid_to": None,
              "history": [step], "checked_through": "20260131", "earlier_unknown": False,
              "attachment": 1, "sha256": DIGEST}
    dated = {item: notice for item in ("Ⅰ/40/51-x", "Ⅰ/40/52-x", "Ⅰ/40/60", "Ⅰ/1/1")}
    rows, unreadable = notice_rows(latest, {"Ⅰ/1/1"}, dated)
    assert [row["item_id"] for row in rows] == ["Ⅰ/40/51-x", "Ⅰ/40/52-x", "Ⅰ/40/60"] and not unreadable
    disambiguate(rows)
    assert [row["title"] for row in rows] == ["cisplatin + etoposide (40/51-x)", "cisplatin + etoposide (40/52-x)",
                                              "imatinib"]
    rows = rows[2:]
    entry = series_document(rows[0], "hira_onc")["entries"][0]
    assert entry["body"] == "" and entry["link_only"] is True and "book_pages" not in entry
    assert entry["notice_url"] == entry["source_url"] == BOARD.format(4)
    assert series_document(rows[0], "hira_onc")["version"]["발령번호"] == "2026-88"
    from drug_criteria.verify.coverage import approved_book_record

    document = series_document(rows[0], "hira_onc")
    approved = approved_book_record(document, document["entries"][0], "criteria/x.html")
    assert (approved["effective_date"], approved["notice_number"], approved["body"]) == ("20260402", "2026-88", "")
    document["entries"][0]["body"] = "공고 본문"
    with pytest.raises(ValueError):
        approved_book_record(document, document["entries"][0], "criteria/x.html")


def dated_record(entry):
    page = book_row()
    apply_notice_dates(page, entry)
    source = page["source"]
    return {**record(page), **{name: source[name] for name in ("notice_checked_through", "notice_earlier_unknown",
                                                               "notice_intervals") if name in source}}


def check_formatting_rows(rebuilt):
    from drug_criteria.l1.hira_onc_notices import item_cells, notice_text_files
    from drug_criteria.parsing.hira_onc import disease_heading
    from drug_criteria.parsing.hira_onc_notices import formatting_key, read_notice

    first = {}
    for line in ITEMS.read_text(encoding="utf-8").splitlines():
        row = json.loads(line)
        first.setdefault(row["item_id"], row)
    families = {disease_heading(row["path"][2]) for row in first.values()}
    notices = {notice["id"]: notice for notice in json.loads((RAW / "onc.json").read_text(encoding="utf-8"))}
    readings, checked = {}, set()
    for edition in rebuilt["editions"]:
        for event in edition["events"]:
            item = event["key"]["value"]
            if item not in FORMATTING_DATED or event["operation"] != "new" or event.get("effective_date"):
                continue
            evidence = event["evidence"]
            if evidence["edition_id"] not in readings:
                files = notice_text_files(RAW, notices[evidence["edition_id"]])
                readings[evidence["edition_id"]] = read_notice(
                    [(RAW / file["file"], file["format"], int(file["ordinal"])) for file in files], families,
                    enactment=edition["notice"] == "2006-1")
            rows = {row.cells for row in readings[evidence["edition_id"]].rows
                    if row.table == evidence["table"] and row.row == evidence["row"]
                    and row.attachment == evidence["attachment"] and row.side in {"new", "body"}}
            assert len(rows) == 1, item
            cells, = rows
            rules = frozenset(FORMATTING_DATED[item])
            booklet = item_cells(first[item])
            assert formatting_key(booklet, frozenset()) != formatting_key(cells, frozenset()), item
            assert formatting_key(booklet, rules) == formatting_key(cells, rules), item
            for rule in rules:
                assert formatting_key(booklet, rules - {rule}) != formatting_key(cells, rules - {rule}), (item, rule)
            checked.add(item)
    assert checked == set(FORMATTING_DATED)


def real_inputs():
    if not (RAW / "onc.json").is_file() or not ITEMS.is_file():
        pytest.skip("항암요법 공고 원본 없음")
    if not shutil.which("rhwp") and not os.environ.get("RHWP_BIN"):
        pytest.skip("rhwp 실행 파일 없음")
    pytest.importorskip("pdfplumber")


CHECKPOINTS = {
    "Ⅰ/24/22": ("2014-238", "20141201", [("20141201", "전부개정 문구 시행", "2014-238")]),
    "Ⅰ/7-1/1.고식적요법(palliative)/가.투여단계:1차(first-line)/1": (
        "2019-417", "20200101", [("20080701", "최초 수록", "2008-5"), ("20200101", "문구 시행", "2019-417")]),
    "Ⅰ/16/15": ("2021-46", "20210301", [("20060109", "최초 수록", "2006-1"), ("20210301", "문구 시행", "2021-46")]),
    "Ⅰ/29/대상·단계 명시/2": (
        "2024-174", "20240701", [("20210401", "최초 수록", "2021-88"), ("20240701", "문구 시행", "2024-174")]),
    "Ⅰ/19/13": ("2025-152", "20250701", [("20060109", "최초 수록", "2006-1"), ("20250701", "문구 시행", "2025-152")]),
    "Ⅰ/7-1/1.고식적요법(palliative)/가.투여단계:1차(first-line)/3": (
        "2026-88", "20260402", [("20220501", "문구 시행", "2022-113"), ("20260402", "변경", "2026-88")]),
    "Ⅰ/13/1.고식적요법(palliative)/가.투여단계:1차또는1차이상/6": (
        "2026-88", "20260402", [("20260402", "문구 시행", "2026-88")]),
}
FORMATTING_DATED = {
    "Ⅰ/12/2.고식적요법(palliative)/가.투여단계:1차(firstline)/1": {"reference_mark"},
    "Ⅰ/21/대상·단계 명시/3": {"punctuation"},
    "Ⅰ/25/대상·단계 명시/1": {"field_label", "row_break"},
    "Ⅰ/29/12": {"quotes"},
    "Ⅰ/29/대상·단계 명시/4": {"footnote_mark", "row_break"},
    "Ⅰ/3/2.고식적요법(palliative)/가.투여단계:1차/2": {"reference_mark"},
    "Ⅰ/31/대상·단계 명시/1.새로이진단된다발골수종/6": {"row_break"},
    "Ⅰ/31/대상·단계 명시/1.새로이진단된다발골수종/8": {"field_label"},
    "Ⅰ/34/대상·단계 명시/5": {"row_break"},
    "Ⅰ/36/대상·단계 명시/13": {"punctuation", "row_break"},
    "Ⅰ/39/11": {"row_break"},
    "Ⅰ/39/12": {"row_break"},
    "Ⅰ/39/13": {"row_break"},
    "Ⅰ/39/16": {"punctuation", "row_break"},
    "Ⅰ/39/17": {"punctuation"},
    "Ⅰ/39/21": {"punctuation"},
    "Ⅰ/39/３": {"row_break"},
    "Ⅰ/39/４": {"row_break"},
    "Ⅰ/39/６": {"row_break"},
    "Ⅰ/40/1": {"row_break"},
    "Ⅰ/40/12": {"row_break"},
    "Ⅰ/40/17": {"row_break"},
    "Ⅰ/40/18": {"row_break"},
    "Ⅰ/40/22": {"row_break"},
    "Ⅰ/40/24": {"row_break"},
    "Ⅰ/40/25": {"row_break"},
    "Ⅰ/40/27": {"punctuation", "row_break"},
    "Ⅰ/40/28": {"row_break"},
    "Ⅰ/40/38": {"row_break"},
    "Ⅰ/40/39": {"row_break"},
    "Ⅰ/40/40": {"row_break"},
    "Ⅰ/40/41": {"row_break"},
    "Ⅰ/40/42": {"row_break"},
    "Ⅰ/40/43": {"row_break"},
    "Ⅰ/40/44": {"row_break"},
    "Ⅰ/40/46": {"row_break"},
    "Ⅰ/40/47": {"row_break"},
    "Ⅰ/40/5": {"row_break"},
    "Ⅰ/40/7": {"row_break"},
    "Ⅰ/40/9": {"punctuation", "row_break"},
}
SCOPES = {
    "45651/1": ("Ⅰ/3/2.고식적요법(palliative)/라.투여단계:3차이상/1",),
    "45652/1": "outside_rows", "45652/2": "outside_rows",
    "45653/1": "addition", "45653/2": "addition", "45653/3": "addition",
    "45653/4": tuple(sorted(f"Ⅰ/15/{number}" for number in (1, 2, 3, 4, 8, 9, 10, 11, 15))),
    "45655/1": "addition", "45655/2": ("Ⅰ/39/16",), "45656/1": "addition", "45656/2": "addition",
    "45658/1": "outside_rows",
    **{f"45659/{number}": "outside_rows" for number in range(1, 6)},
    "45660/1": ("Ⅰ/40/46",), "45660/2": "outside_rows",
    "45660/3": ("Ⅰ/3/2.고식적요법(palliative)/가.투여단계:1차/1",),
    "45660/4": ("Ⅰ/3/2.고식적요법(palliative)/가.투여단계:1차/2",),
    **{f"45660/{number}": ("Ⅰ/35/대상·단계 명시/15",) for number in range(5, 9)},
    "45660/9": "addition",
}
DISPOSITIONS = {
    "Ⅰ/40/16": "Ⅰ/3/2.고식적요법(palliative)/가.투여단계:1차/5",
    "Ⅰ/40/19": "Ⅰ/4/2.고식적요법(palliative)/가.투여단계:1차/1",
    "Ⅰ/40/29": "Ⅰ/11/1.고식적요법(palliative)/15", "Ⅰ/40/30": "Ⅰ/11/1.고식적요법(palliative)/14",
    "Ⅰ/40/10": "Ⅰ/3/2.고식적요법(palliative)/가.투여단계:1차/10",
    "Ⅰ/40/11": "Ⅰ/3/2.고식적요법(palliative)/가.투여단계:1차/9",
    "Ⅰ/40/10-0fa3c51e05": "Ⅰ/2/4.고식적요법(palliative)/가.투여단계:1차(first-line)/10",
    "Ⅰ/40/11-54ebf51b2b": "Ⅰ/2/4.고식적요법(palliative)/가.투여단계:1차(first-line)/11",
    "Ⅰ/40/28": "Ⅰ/10/4.유지요법(maintenance)/3",
}
CARE_DATES = {
    "Ⅰ/11/1.고식적요법(palliative)/14": [("20251231", "시행 전"), ("20260101", "시행 중"), ("20260401", "시행 중")],
    "Ⅰ/7-1/1.고식적요법(palliative)/가.투여단계:1차(first-line)/3": [
        ("20220430", "시행 전"), ("20220501", "시행 중"), ("20260401", "시행 중")],
    "Ⅰ/40/10-0fa3c51e05": [("20251231", "시행 전"), ("20260101", "시행 중"), ("20261001", "종료")],
    "Ⅰ/39/11": [("20250901", "시행 중"), ("20260501", "시행 중"), ("20261208", "시행 중")],
    "Ⅰ/39/16": [("20150228", "시행 전"), ("20150301", "시행 중"), ("20260501", "시행 중"), ("20261208", "시행 중")],
    "Ⅰ/39/16+6ed0897b4a": [("20230531", "시행 전"), ("20230601", "시행 중"), ("20260430", "시행 중"),
                           ("20260501", "해당일 확인 불가")],
    "Ⅰ/15/12": [("20180430", "시행 전"), ("20180501", "시행 중")],
    "Ⅰ/35/대상·단계 명시/15+마1dd4bf0567": [("20260831", "시행 전"), ("20260901", "시행 중")],
    "Ⅰ/15/15": [("20230331", "시행 전"), ("20230401", "시행 중"), ("20260331", "시행 중"),
                ("20260401", "해당일 확인 불가")],
    "Ⅰ/15/13": [("20261208", "시행 중")],
    "Ⅰ/39/21": [("20220228", "시행 전"), ("20220301", "시행 중"), ("20260601", "시행 중")],
    "Ⅰ/3/2.고식적요법(palliative)/라.투여단계:3차이상/1": [("20260131", "시행 중"), ("20260201", "해당일 확인 불가")],
    "Ⅰ/40/48+977244e526": [("20260331", "시행 전"), ("20260401", "시행 중")],
    "Ⅰ/39/11+efbbc00eb0": [("20260430", "시행 전"), ("20260501", "시행 중")],
    "Ⅰ/39/３": [("20060109", "시행 중"), ("20120430", "시행 중"), ("20120501", "해당일 확인 불가"),
                ("20131001", "해당일 확인 불가"), ("20141130", "해당일 확인 불가"), ("20141201", "시행 중")],
    "Ⅰ/40/28": [("20261031", "시행 중"), ("20261101", "종료"), ("20261208", "종료"), ("20261209", "해당일 확인 불가")],
    "Ⅰ/40/16": [("20250604", "시행 전"), ("20250605", "시행 중"), ("20251231", "시행 중"), ("20260101", "종료"),
                ("20261208", "종료"), ("20261209", "해당일 확인 불가")],
    "Ⅰ/40/19": [("20250604", "시행 전"), ("20250605", "시행 중"), ("20251231", "시행 중"), ("20260101", "종료")],
    "Ⅰ/40/21": [("20250831", "시행 전"), ("20250901", "시행 중"), ("20261001", "시행 중")],
    "Ⅰ/28/대상·단계 명시/18": [("20261130", "해당일 확인 불가"), ("20261201", "시행 중"), ("20261207", "시행 중")],
    "Ⅰ/35/대상·단계 명시/18": [("20261130", "해당일 확인 불가"), ("20261201", "시행 중"), ("20261207", "시행 중")],
    "Ⅰ/39/20": [("20210430", "해당일 확인 불가"), ("20210501", "종료"), ("20210606", "종료"), ("20210607", "시행 중")],
    "Ⅰ/39/20+6adb2d111f": [("20210430", "해당일 확인 불가"), ("20210501", "종료"), ("20210606", "종료"),
                           ("20210607", "시행 중")],
    "Ⅰ/39/12": [("20070831", "시행 전"), ("20070901", "시행 중"), ("20120501", "해당일 확인 불가")],
    "Ⅰ/39/12+b21b8d5cab": [("20070831", "시행 전"), ("20070901", "시행 중")],
    "Ⅰ/39/13": [("20071119", "시행 전"), ("20071120", "시행 중")],
    "Ⅰ/39/13+ea260951db": [("20071119", "시행 전"), ("20071120", "시행 중")],
    "Ⅰ/40/45": [("20250604", "시행 전"), ("20250605", "시행 중"), ("20260531", "시행 중")],
    "Ⅰ/40/14": [("20250604", "시행 전"), ("20250605", "시행 중"), ("20260101", "시행 중")],
}
NEWLY_DATABLE = {
    "Ⅰ/10/4.유지요법(maintenance)/3": [("20261031", "시행 전"), ("20261101", "시행 중"), ("20261208", "시행 중")],
    "Ⅰ/40/10-0fa3c51e05": [("20260101", "시행 중"), ("20260930", "시행 중"), ("20261001", "종료")],
    "Ⅰ/14/4.고식적요법(palliative)/가.투여단계:1차/1": [("20260930", "시행 전"), ("20261001", "시행 중"),
                                                     ("20261208", "시행 중")],
}
UNDATED = {
    "Ⅰ/1/1.수술후보조요법(adjuvant)/1": "restated_only",
    "Ⅰ/11/1.고식적요법(palliative)/11": "annotation_conflict",
}


def test_notice_ledger_rebuilds_from_hashed_attachments_with_checkpoints(tmp_path):
    real_inputs()
    from drug_criteria.l1.hira_onc_notices import ITEM_NOTICE, RESTATEMENT, build

    rebuilt, report = build(RAW, ITEMS, as_of="20261209")
    if LEDGER.is_file():
        assert rebuilt == {**json.loads(LEDGER.read_text(encoding="utf-8")), "covered_until": "20261209"}
    write_ledger(tmp_path, rebuilt)
    (tmp_path / "items").mkdir()
    (tmp_path / "raw_hira").mkdir()
    for name in ("hira_onc.jsonl", "hira_onc.reconciliation.jsonl"):
        shutil.copyfile(ITEMS.with_name(name), tmp_path / "items" / name)
    shutil.copyfile(RAW / "onc.json", tmp_path / "raw_hira" / "onc.json")
    assert sorted(item for item, outcome in report["outcomes"].items() if outcome.get("notice_addition")) == [
        "Ⅰ/35/대상·단계 명시/15+마1dd4bf0567", "Ⅰ/39/11+efbbc00eb0", "Ⅰ/39/16+8a7874581f", "Ⅰ/39/21+ca6fdf3e9b",
        "Ⅰ/40/48+977244e526", "Ⅰ/40/53+9ffb0b28a2", "Ⅰ/40/54+c18f1a41a1"]
    assert report["split_rows"] == 7 and report["split_records"] == 17
    assert {item: outcome["title"] for item, outcome in report["outcomes"].items()
            if outcome.get("part_of") == "Ⅰ/39/16"} == {"Ⅰ/39/16": "ruxolitinib", "Ⅰ/39/16+6ed0897b4a": "fedratinib"}
    assert {item: outcome.get("successor") for item, outcome in report["outcomes"].items()
            if outcome.get("disposition") == "급여 전환"} == DISPOSITIONS
    locators = {event["key"]["value"]: event["evidence"] for edition in rebuilt["editions"]
                for event in edition["events"] if event["operation"] == "new"}
    assert locators["Ⅰ/11/1.고식적요법(palliative)/14"]["table"] != locators["Ⅰ/40/10-0fa3c51e05"]["table"]
    (tmp_path / "collection.json").write_text(json.dumps({"last_success_date": "20261208"}), encoding="utf-8")
    (tmp_path / "raw_hira" / "listings.json").write_text(json.dumps({"onc_board_checked_on": "20261208"}),
                                                         encoding="utf-8")
    records = [json.loads(line) for line in ITEMS.with_name("hira_onc.reconciliation.jsonl").read_text(
        encoding="utf-8").splitlines() if line]
    by_scope, open_notices = resolutions(records, latest_texts(ITEMS))
    assert not open_notices and {key: value[0] if value[0] != "rows" else value[1]
                                 for key, value in by_scope.items()} == SCOPES
    assert reconciled_through(ITEMS.with_name("hira_onc.reconciliation.jsonl"), "20261208",
                              board_notices(RAW / "onc.json")) == "20261208"
    origins = {(edition["url"], attachment["sha256"], None)
               for edition in json.loads((RAW / "onc.json").read_text(encoding="utf-8"))
               for attachment in edition["attachments"] if attachment.get("file")}
    current = notice_history(tmp_path, origins, "20261208")
    for item, (notice, start, steps) in CHECKPOINTS.items():
        assert current[item]["notice"] == notice and current[item]["valid_from"] == start
        assert [(step["effective_date"], step["kind"], step["notice"]) for step in current[item]["history"]] == steps
    assert current["Ⅰ/21/11"]["notice"] == "2014-238" and current["Ⅰ/21/11"]["valid_to"] == "20251201"
    for item, reason in UNDATED.items():
        assert item not in current and report["outcomes"][item]["reason"] == reason
    deletions, booked = {}, set()
    for line in ITEMS.read_text(encoding="utf-8").splitlines():
        row = json.loads(line)
        if row["action"] == "baseline":
            booked.add(row["item_id"])
        elif row["action"] == "삭제" and row["item_id"] in booked:
            deletions[row["item_id"]] = row["valid_from"]
    replayed = ledger_from_json(**rebuilt)
    for item, removed in deletions.items():
        before = (date(int(removed[:4]), int(removed[4:6]), int(removed[6:])) - timedelta(days=1)).strftime("%Y%m%d")
        assert replayed.code_states(item, before) == (set() if current[item].get("deleted_only") else {"active"})
        assert replayed.code_states(item, removed) == {"ended"}
        assert current[item]["valid_to"] == removed
        assert current[item]["history"][-1]["kind"] == "삭제"
        member = notice_member(dated_record(current[item]))
        assert member_state(member, removed) == "종료"
        assert member_state(member, before) == ("해당일 확인 불가" if current[item].get("deleted_only") else "시행 중")
    assert len(deletions) == 16 and sum(bool(current[item].get("deleted_only")) for item in deletions) == 6
    for item, states in CARE_DATES.items():
        member = notice_member(dated_record(current[item]))
        assert [(day, member_state(member, day)) for day, _ in states] == states, item
    ruxolitinib = current["Ⅰ/39/16"]
    assert (ruxolitinib["notice"], ruxolitinib["valid_from"]) == ("2015-25", "20150301")
    assert [(step["effective_date"], step["kind"], step["notice"]) for step in ruxolitinib["history"]] == [
        ("20150301", "최초 수록", "2015-25"), ("20230601", "문구 재수록", "2023-156")]
    assert [step["notice"] for step in notice_steps(dated_record(ruxolitinib))] == ["2015-25"]
    assert notice_steps(dated_record(current["Ⅰ/40/28"]))[-1] == {
        "effective_date": "20261101", "notice": "2026-232", "kind": "삭제",
        "url": "https://www.hira.or.kr/bbsDummy.do?pgmid=HIRAA030023010000&brdScnBltNo=4&brdBltNo=45662"}
    assert [(step["effective_date"], step["kind"], step["notice"]) for step in current["Ⅰ/39/20"]["history"]] == [
        ("20210501", "삭제", "2021-129"), ("20210607", "문구 시행", "2021-164")]
    for item, states in NEWLY_DATABLE.items():
        assert current[item]["checked_through"] == "20261208"
        member = notice_member(dated_record(current[item]))
        assert [(day, member_state(member, day)) for day, _ in states] == states
        assert notice_member({**dated_record(current[item]), "notice_checked_through": "20260131"}) is not None
        assert member_state({**member, "proof": [{"checked_through": "20260131"}]}, states[1][0]) == "해당일 확인 불가"
    assert {item: set(outcome["formatting_rules"]) for item, outcome in report["outcomes"].items()
            if outcome.get("formatting_rules")} == FORMATTING_DATED
    check_formatting_rows(rebuilt)
    latest, first = {}, {}
    for line in ITEMS.read_text(encoding="utf-8").splitlines():
        row = json.loads(line)
        latest[row["item_id"]] = row
        first.setdefault(row["item_id"], row)
    ledger = ledger_from_json(**rebuilt)
    texts = {segment.key.identity.value: field.value for segment in ledger.replay("20261208")
             if segment.status == "active" for field in segment.assignments if field.name == "text_sha256"}
    assert texts and all(text_digest(latest[item]["text"]) == digest for item, digest in texts.items() if "+" not in item)
    effective = {edition["notice"]: edition["effective_date"] for edition in rebuilt["editions"]}
    checked = 0
    for item, entry in current.items():
        if item not in first:
            continue
        steps = [step for step in entry["history"] if "문구 시행" in step["kind"] and step["effective_date"] < "20251001"]
        cited = {f"{year}-{int(number)}" for year, number in ITEM_NOTICE.findall(first[item]["text"])}
        if first[item]["action"] != "baseline" or not steps or not cited:
            continue
        checked += 1
        assert all(effective.get(notice, "") <= steps[0]["effective_date"] for notice in cited)
        assert steps[0]["notice"] in cited or steps[0]["notice"] == RESTATEMENT
    assert checked > 150
    from copy import deepcopy
    from drug_criteria.l1.hira_onc_notices import NoticeCorpus, unresolved_locators
    from drug_criteria.parsing.hira_onc import disease_heading

    corpus = NoticeCorpus.__new__(NoticeCorpus)
    corpus.sentences = {}
    corpus.raw_dir, corpus.families = RAW, {disease_heading(row["path"][2]) for row in first.values()}
    corpus.notices = json.loads((RAW / "onc.json").read_text(encoding="utf-8"))
    corpus.files, corpus.readings, corpus.extra, corpus.grids, corpus.grid_texts = {}, {}, {}, {}, {}
    january = next(edition for edition in rebuilt["editions"] if edition["id"] == "45650")
    events = {event["key"]["value"]: event for event in january["events"]}
    cervical, lung = deepcopy(events["Ⅰ/11/1.고식적요법(palliative)/14"]), events["Ⅰ/40/10-0fa3c51e05"]
    assert unresolved_locators(corpus, [{**january, "events": [cervical]}]) == []
    cervical["evidence"] = lung["evidence"]
    cervical["first_listing"]["evidence"] = lung["evidence"]
    assert {issue[4] for issue in unresolved_locators(corpus, [{**january, "events": [cervical]}])} == {"regimen"}
    removal = deepcopy(next(event for event in january["events"] if event["operation"] == "delete"))
    placed = next(event for event in january["events"] if event["operation"] == "new"
                  and not any(field["name"] == "listed" for field in event.get("patch", ())))
    removal["evidence"] = placed["evidence"]
    assert unresolved_locators(corpus, [{**january, "events": [removal]}])
    editions = {edition["id"]: edition for edition in rebuilt["editions"]}
    october = editions["45662"]
    events = {event["key"]["value"]: event for event in october["events"]}
    transplant = deepcopy(events["Ⅰ/40/51-20c047b37c"])
    assert unresolved_locators(corpus, [{**october, "events": [transplant]}]) == []
    transplant["evidence"] = transplant["first_listing"]["evidence"] = deepcopy(events["Ⅰ/40/52-20c047b37c"]["evidence"])
    assert {issue[4] for issue in unresolved_locators(corpus, [{**october, "events": [transplant]}])} == {"serial"}
    may = editions["45655"]
    ruxolitinib_pv = deepcopy(next(event for event in may["events"] if event["key"]["value"] == "Ⅰ/39/11+efbbc00eb0"))
    assert unresolved_locators(corpus, [{**may, "events": [ruxolitinib_pv]}]) == []
    fedratinib = {**ruxolitinib_pv["evidence"], "table": "table-4/3/0", "row": 1}
    ruxolitinib_pv["evidence"] = ruxolitinib_pv["first_listing"]["evidence"] = fedratinib
    assert {issue[4] for issue in unresolved_locators(corpus, [{**may, "events": [ruxolitinib_pv]}])} == {"regimen"}
    april = editions["45653"]
    quizartinib = deepcopy(next(event for event in april["events"] if event["key"]["value"] == "Ⅰ/40/53+9ffb0b28a2"))
    assert unresolved_locators(corpus, [{**april, "events": [quizartinib]}]) == []
    quizartinib["first_listing"]["date"] = "20260331"
    assert "listing_date" in {issue[4] for issue in unresolved_locators(corpus, [{**april, "events": [quizartinib]}])}
    sarcoma = editions["45646"]
    events = {event["key"]["value"]: event for event in sarcoma["events"]}
    for item, partner in (("Ⅰ/19/8", "Ⅰ/19/33"), ("Ⅰ/22/3", "Ⅰ/22/11")):
        moved = deepcopy(events[item])
        assert unresolved_locators(corpus, [{**sarcoma, "events": [moved]}]) == []
        moved["evidence"] = deepcopy(events[partner]["evidence"])
        assert {issue[4] for issue in unresolved_locators(corpus, [{**sarcoma, "events": [moved]}])} == {"serial"}
    revision = editions["45507"]
    events = {event["key"]["value"]: event for event in revision["events"]}
    brain = deepcopy(events["Ⅰ/20/16"])
    assert unresolved_locators(corpus, [{**revision, "events": [brain]}]) == []
    brain["evidence"] = deepcopy(events["Ⅰ/23/1"]["evidence"])
    assert {issue[4] for issue in unresolved_locators(corpus, [{**revision, "events": [brain]}])} == {"serial"}
    for field in brain["patch"]:
        if field["name"] == "row_serial":
            field["value"] = "1"
    assert {issue[4] for issue in unresolved_locators(corpus, [{**revision, "events": [brain]}])} == {"section"}
