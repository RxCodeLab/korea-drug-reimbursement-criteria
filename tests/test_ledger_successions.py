import copy
import json

import pytest

from drug_criteria.contracts.criteria_constants import norm_title
from drug_criteria.contracts.ledger_successions import checked_successions
from drug_criteria.contracts.paths import LEDGER_SUCCESSIONS
from drug_criteria.l1.benefit_records import item_id, item_key, make_revision, revision_id
from drug_criteria.l1.hira_guideline import link_revisions as link_guidelines, parse_item
from drug_criteria.l1.hira_records import timeline
from drug_criteria.l1.mohw_benefit import end_successions as end_benefit_successions, verify_revisions
from drug_criteria.l1.mohw_drug import consolidate_notices, end_successions, link_revisions, validate
from drug_criteria.parsing.hira_guideline import deletion_banner


DIGEST = "a" * 64
OTHER = "b" * 64
URL = "https://law.go.kr/flDownload.do?flSeq=1"


def notice(seq, number, issued, date):
    return {"행정규칙일련번호": seq, "발령번호": number, "발령일자": issued, "시행일자": date}


def entry(title, body, *, action="신설", class_no="219", identity=None, ordinal=1, digest=DIGEST):
    return {"action": action, "title": title, "class_no": class_no, "class_header": f"[{class_no}]",
            "block_identity": identity or norm_title(class_no, title), "body": body,
            "attachment_ordinal": ordinal, "attachment_sha256": digest}


def save(directory, version, entries, attachments=None):
    attachments = attachments or [{"ordinal": 1, "sha256": DIGEST, "source_url": URL}]
    (directory / f"{version['행정규칙일련번호']}.json").write_text(json.dumps({
        "version": version, "complete": True, "attachments": attachments, "entries": entries,
    }, ensure_ascii=False), encoding="utf-8")


def claim(series, predecessor, notice_no, valid_from, successor, end, sequence, *, digest=DIGEST, locator="표 1 2행",
          treatment="rename"):
    return {"series": series, "treatment": treatment,
            "predecessor": {"item_id": predecessor, "notice_no": notice_no, "valid_from": valid_from},
            "successor": {"item_id": successor}, "end": end,
            "evidence": {"notice_no": "2024-20", "sequence": sequence, "attachment_ordinal": 1,
                         "attachment_sha256": digest, "locator": locator, "role": "comparison"},
            "reviewed_on": "20261208", "finding": "대비표 현행 칸이 이전 항목 본문과 같다."}


def drug_split(tmp_path):
    first = notice("1", "2024-10", "20240101", "20240201")
    second = notice("2", "2024-20", "20240501", "20240601")
    save(tmp_path, first, [entry("예시 정제", "기준")])
    save(tmp_path, second, [entry("예시 경구제", "새 기준")])
    histories, unplaced = consolidate_notices([first, second], tmp_path)
    assert not unplaced
    return [first, second], link_revisions(histories)


def test_tracked_succession_claims_are_well_formed():
    claims = json.loads(LEDGER_SUCCESSIONS.read_bytes())
    drug, benefit = checked_successions(claims, "mohw_drug"), checked_successions(claims, "mohw_benefit")
    assert (len(drug), len(benefit)) == (5, 7)
    assert {row["evidence"]["notice_no"] for row in drug} == {"2018-280", "2020-17", "2022-160", "2026-133", "2026-222"}
    assert {row["evidence"]["notice_no"] for row in benefit} == {
        "2019-221", "2021-183", "2022-283", "2023-56", "2023-228", "2025-130", "2026-107"}
    assert not {"2018-185"} & {row["predecessor"]["notice_no"] for row in claims}
    assert {row["evidence"]["notice_no"] for row in claims if row["treatment"] == "merge"} == {
        "2018-280", "2021-183", "2022-283", "2025-130"}


@pytest.mark.parametrize("damage", ["order", "duplicate", "finding", "role"])
def test_succession_claim_schema_rejects_damage(damage):
    row = claim("mohw_drug", "[219]예시정제", "2024-10", "20240201", "[219]예시경구제", "20240601", "2")
    rows = [row]
    if damage == "order":
        row["end"] = "20240101"
    elif damage == "duplicate":
        rows = [row, copy.deepcopy(row)]
    elif damage == "finding":
        row["finding"] = " "
    else:
        row["evidence"]["role"] = "guess"
    with pytest.raises(ValueError):
        checked_successions(rows, "mohw_drug")


def test_drug_succession_ends_predecessor_on_successor_date(tmp_path):
    notices, records = drug_split(tmp_path)
    before = [row["valid_to"] for row in records]
    assert before == [None, None]
    rows = [claim("mohw_drug", "[219]예시정제", "2024-10", "20240201", "[219]예시경구제", "20240601", "2")]
    records = end_successions(records, rows, notices, tmp_path)
    validate(records)
    old, new = sorted(records, key=lambda row: row["valid_from"])
    assert old["valid_to"] == "20240601" == new["valid_from"]
    assert old["source"]["successor"]["revision_id"] == new["revision_id"]
    assert old["source"]["successor"]["notice_no"] == "2024-20"
    assert old["source"]["successor"]["url"] == URL


@pytest.mark.parametrize("damage", ["digest", "missing_notice", "end", "predecessor_date"])
def test_drug_succession_fails_closed_when_evidence_differs(tmp_path, damage):
    notices, records = drug_split(tmp_path)
    row = claim("mohw_drug", "[219]예시정제", "2024-10", "20240201", "[219]예시경구제", "20240601", "2")
    if damage == "digest":
        row["evidence"]["attachment_sha256"] = OTHER
    elif damage == "missing_notice":
        notices = notices[:1]
    elif damage == "end":
        row["end"] = "20240501"
    else:
        row["predecessor"]["valid_from"] = "20240101"
    with pytest.raises(ValueError, match="약제 승계 근거"):
        end_successions(records, [row], notices, tmp_path)


def test_drug_succession_outside_the_input_is_skipped(tmp_path):
    notices, records = drug_split(tmp_path)
    row = claim("mohw_drug", "[395]다른항목", "2019-313", "20200101", "[395]다른항목2", "20200201", "99")
    assert end_successions(copy.deepcopy(records), [row], notices, tmp_path) == records


def test_closed_drug_row_needs_successor_evidence(tmp_path):
    _, records = drug_split(tmp_path)
    records[0]["valid_to"] = "20240601"
    with pytest.raises(ValueError):
        validate(records)


def test_published_placement_keeps_the_published_identity(tmp_path):
    version = notice("1", "2026-133", "20260620", "20260701")
    title = "일회용 인공누액제 Sodium hyaluronate (품명: 알론점안액 등)"
    save(tmp_path, version, [entry(title, "본문", action="변경", class_no="일반원칙",
                                   identity="[일반원칙]일회용인공누액제")])
    histories, unplaced = consolidate_notices([version], tmp_path)
    assert not unplaced
    assert list(histories) == ["[일반원칙]일회용인공누액제"]


def test_uncorrected_attachment_copy_joins_the_corrected_item(tmp_path):
    version = notice("1", "2022-56", "20220220", "20220301")
    key = "[634]humanimmunoglobuling주사제"
    attachments = [{"ordinal": 3, "sha256": DIGEST, "source_url": URL, "original_name": "별지2._변경_급여기준_1부_수정.hwp"},
                   {"ordinal": 4, "sha256": OTHER, "source_url": URL, "original_name": "별지2. 변경 급여기준 1부.hwp"}]
    save(tmp_path, version, [
        entry("Human Immunoglobulin G 주사제", "가. 본문", action="변경", class_no="634", ordinal=3),
        entry("Human Immunoglobulin G", "가.  본문", action="변경", class_no="634", ordinal=4, digest=OTHER,
              identity=key),
    ], attachments)
    histories, unplaced = consolidate_notices([version], tmp_path)
    assert list(histories) == [key]
    assert histories[key][0]["source"]["locator"] == "1:3:" + key
    issue, = unplaced
    assert issue["reason"] == "같은 고시의 중복 또는 수정 전 첨부"


def test_split_identities_are_merged_and_redirected():
    from drug_criteria.contracts.paths import DATA

    stale = {"[131]triamcinolone", "[634]humanimmunoglobuling"}
    for sequence in ("2100000238406", "2100000209599"):
        document = json.loads((DATA / "normalized" / f"{sequence}.json").read_text(encoding="utf-8"))
        assert not stale & {entry["block_identity"] for entry in document["entries"]}
    redirects = json.loads((DATA / "page_redirects.json").read_text(encoding="utf-8"))
    assert redirects["131-triamcinolone"] == "131-triamcinoloneacetonide주사제"
    assert redirects["634-humanimmunoglobuling"] == "634-humanimmunoglobuling주사제"


def test_reviewed_history_conflicts_cover_the_open_pairs():
    from drug_criteria.verify.coverage import HISTORY_CONFLICTS

    pairs = {frozenset(row["revision_ids"]) for row in json.loads(HISTORY_CONFLICTS.read_bytes())}
    assert pairs == {frozenset(("cb7626eb30a18888", "76f9ef7413ee257c")),
                     frozenset(("cb7626eb30a18888", "cb65e0456a692e5c")),
                     frozenset(("513861b435b82dcf", "3f767b9b04b72195"))}


def merged_gap(tmp_path):
    first = notice("1", "2018-97", "20180501", "20180601")
    middle = notice("2", "2018-280", "20181224", "20190101")
    last = notice("3", "2022-184", "20220728", "20220801")
    save(tmp_path, first, [entry("예시 정제", "기준")])
    save(tmp_path, middle, [entry("대비표", "표", action="comparison")])
    save(tmp_path, last, [entry("예시 정제", "새 기준", action="변경")])
    notices = [first, middle, last]
    row = claim("mohw_drug", "[219]예시정재", "2018-97", "20180601", "[219]예시정제", "20220801", "2",
                treatment="merge")
    row["evidence"]["notice_no"] = "2018-280"
    row["unverified_from"] = "20190101"
    return notices, row


def test_merged_key_split_marks_the_comparison_only_gap_unverified(tmp_path):
    from drug_criteria.rules import evaluate as evaluator
    from drug_criteria.storage.rule_review import load_rule_schema

    notices, row = merged_gap(tmp_path)
    records = end_successions(link_revisions(consolidate_notices(notices, tmp_path)[0]), [row], notices, tmp_path)
    validate(records)
    old, new = records
    assert old["valid_to"] == "20220801" == new["valid_from"] and new["supersedes"] == old["revision_id"]
    assert old["source"]["unverified_from"] == "20190101" and "successor" not in old["source"]
    gap, = old["source"]["unverified_successors"]
    assert (gap["notice_no"], gap["effective"]) == ("2018-280", "20190101")
    quote = {"revision_id": old["revision_id"], "start": 0, "end": len(old["text"]), "quote": old["text"]}
    rule = {"schema_version": 1, "item_id": old["item_id"], "revision_id": old["revision_id"],
            "when": {"type": "all", "conditions": [{"type": "diagnosis_text", "value": "예시", "source": quote}]},
            "outcome": {"status": "covered", "source": quote}, "otherwise": {"status": "not_covered", "source": quote}}
    schema = load_rule_schema()
    evaluator.validate_spans(rule, old, "20181231", schema=schema)
    with pytest.raises(ValueError, match="적용"):
        evaluator.validate_spans(rule, old, "20200601", schema=schema)


def test_merged_key_split_is_rejected_when_the_old_key_remains_or_dates_differ(tmp_path):
    notices, row = merged_gap(tmp_path)
    histories = consolidate_notices(notices, tmp_path)[0]
    for change in ({"end": "20220901"}, {"unverified_from": "20190201"}):
        with pytest.raises(ValueError):
            end_successions(link_revisions(histories), [{**row, **change}], notices, tmp_path)
    split = {**row, "predecessor": dict(row["predecessor"], item_id="[219]예시정제"),
             "successor": {"item_id": "[219]예시정재"}}
    with pytest.raises(ValueError):
        end_successions(link_revisions(histories), [split], notices, tmp_path)


def test_unverified_gap_is_only_for_merged_drug_claims():
    for series, treatment in (("mohw_benefit", "merge"), ("mohw_drug", "rename")):
        row = claim(series, "a", "2018-97", "20180601", "b", "20220801", "2", treatment=treatment)
        row["unverified_from"] = "20190101"
        with pytest.raises(ValueError):
            checked_successions([row], series)
    with pytest.raises(ValueError):
        checked_successions([claim("mohw_drug", "a", "2018-97", "20180601", "b", "20220801", "2",
                                   treatment="split")], "mohw_drug")


def benefit_history(identity, date, text, notice_no, *, start_unknown=False, **fields):
    source = {"notice_no": notice_no, "item": identity, **fields}
    if start_unknown:
        source["start_unknown"] = True
    return make_revision(item_id(item_key(identity)), identity, date, text, "변경", source)


def benefit_case(old_text):
    old = {"path": ["Ⅰ. 행위"], "항목": "자654", "제목": "2부위 이상 시행 시"}
    new = {"path": ["Ⅰ. 행위"], "항목": "자654·자654-2", "제목": "2부위 이상 시행 시"}
    prior = benefit_history(old, "20230329", "좌·우 각각 산정", "2023-56")
    observed = benefit_history(new, None, old_text, "2026-107", start_unknown=True)
    revised = benefit_history(new, "20260501", "좌·우 및 자654-2 산정", "2026-107")
    observed["valid_to"], revised["supersedes"] = "20260501", observed["revision_id"]
    histories = {prior["item_id"]: [prior], revised["item_id"]: [observed, revised]}
    location = {"table": 1, "rows": [6, 6], "cells": [[6, 0], [6, 1]]}
    document = {"version": {"행정규칙일련번호": "7", "발령번호": "2024-20", "시행일자": "20260501"},
                "entries": [{"old_identity": new, "old_text": old_text, "locator": {"old": location},
                             "source": {"attachment_ordinal": 1, "attachment_sha256": DIGEST, "url": URL}}]}
    row = claim("mohw_benefit", prior["item_id"], "2023-56", "20230329", revised["item_id"], "20260501", "7",
                locator=location)
    return histories, document, row


def test_benefit_succession_matches_comparison_cell_across_middle_dot_forms():
    histories, document, row = benefit_case("좌･우 각각 산정")
    end_benefit_successions(histories, [document], [row])
    prior, = histories[row["predecessor"]["item_id"]]
    assert prior["valid_to"] == "20260501"
    assert prior["source"]["successor"]["revision_id"] == histories[row["successor"]["item_id"]][1]["revision_id"]
    verify_revisions([revision for history in histories.values() for revision in history])


def test_benefit_key_split_merges_into_the_successor_item():
    histories, document, row = benefit_case("좌･우 각각 산정")
    row["treatment"] = "merge"
    prior, = histories[row["predecessor"]["item_id"]]
    observed, revised = histories[row["successor"]["item_id"]]
    revised["source"]["baseline_missing"] = True
    end_benefit_successions(histories, [document], [row])
    assert list(histories) == [row["successor"]["item_id"]]
    moved, current = histories[row["successor"]["item_id"]]
    assert current is revised and moved is prior and moved["item_id"] == revised["item_id"]
    assert moved["revision_id"] == revision_id(revised["item_id"], "20230329", "좌·우 각각 산정")
    assert (moved["valid_to"], revised["supersedes"]) == ("20260501", moved["revision_id"])
    assert "successor" not in moved["source"] and "baseline_missing" not in revised["source"]
    assert moved["source"]["merged_key"]["item_id"] == row["predecessor"]["item_id"]
    verify_revisions(histories[row["successor"]["item_id"]])


def test_benefit_key_split_merge_rejects_an_observation_with_other_text():
    histories, document, row = benefit_case("좌･우 각각 산정")
    row["treatment"] = "merge"
    histories[row["successor"]["item_id"]][0]["text"] = "다른 본문"
    with pytest.raises(ValueError, match="병합"):
        end_benefit_successions(histories, [document], [row])


def test_benefit_succession_rejects_a_different_current_cell():
    histories, document, row = benefit_case("좌·우 중 한쪽만 산정")
    with pytest.raises(ValueError, match="보험급여 승계 근거"):
        end_benefit_successions(histories, [document], [row])


def test_benefit_succession_moves_pending_uncertainty_to_the_successor():
    histories, document, row = benefit_case("좌･우 각각 산정")
    prior, = histories[row["predecessor"]["item_id"]]
    prior["source"].update(end_unknown=True, unverified_from="20260701")
    end_benefit_successions(histories, [document], [row])
    successor = histories[row["successor"]["item_id"]][1]
    assert "unverified_from" not in prior["source"] and "end_unknown" not in prior["source"]
    assert successor["source"]["unverified_from"] == "20260701"
    assert successor["source"]["uncertainty_from_predecessor"] == prior["item_id"]


def test_benefit_succession_without_a_dated_successor_keeps_the_pending_date_on_the_link():
    histories, document, row = benefit_case("좌･우 각각 산정")
    prior, = histories[row["predecessor"]["item_id"]]
    prior["source"].update(end_unknown=True, unverified_from="20260701")
    observed, revised = histories[row["successor"]["item_id"]]
    revised["valid_to"] = "20260601"
    end_benefit_successions(histories, [document], [row])
    assert "unverified_from" not in prior["source"] and "end_unknown" not in prior["source"]
    assert prior["source"]["successor"]["pending_from"] == "20260701"
    assert "unverified_from" not in revised["source"]


def test_closed_benefit_row_needs_successor_evidence():
    histories, _, _ = benefit_case("좌･우 각각 산정")
    prior, = next(iter(histories.values()))
    with pytest.raises(ValueError, match="후속 개정 없이 종료"):
        verify_revisions([dict(prior, valid_to="20260501")])


GUIDELINE_ROW = {"id": "20241024-1-0001", "reference": "공고 제2024-235호(행위)", "title": "척추수술",
                 "posted": "20241024", "url": "https://www.hira.or.kr/item.do?id=1",
                 "html": "guideline/item.html", "category": "심사지침"}


def guideline_html(banner, body):
    return f"<div class='view'>☞ 삭제<br>{banner}<br>-----------<br>{body}</div>".encode()


def test_deletion_banner_reads_the_deleting_notice_only():
    banner = deletion_banner("☞ 삭제\n\n건강보험심사평가원 공고 제2021-333호(2022.1.1. 진료분부터 적용)\n\n"
                             "고시 제2021-323호(2022.1.1. 시행)\n\n■ 공고 개정사유\n-----\n이전 본문")
    assert (banner["notice_no"], banner["effective"], banner["content"]) == ("2021-333", "20220101", "이전 본문")
    assert deletion_banner("1. 본문\n☞ 삭제") is None


def test_deleted_guideline_closes_on_the_deleting_notice_date():
    item = parse_item(dict(GUIDELINE_ROW), guideline_html(
        "■ 공고 제2024-282호('25.1.1. 시행)", "■ 공고번호(시행일자)<br>공고 제2024-235호(2024.11.1.)<br>1. 척추수술 원칙"))
    assert item["replacement"]["notice_no"] == "2024-282" and "☞" not in item["text"]
    failures = []
    kept, deletion = timeline(link_guidelines([item], failures), failures)
    assert failures == []
    assert kept["valid_to"] == deletion["valid_from"] == "20250101"
    assert deletion["status"] == "deleted" and deletion["source"]["notice_no"] == "2024-282"


def test_deletion_only_guideline_posting_is_excluded():
    row = dict(GUIDELINE_ROW, id="20220101-8-0001", reference="공고 제2021-333호(행위)", posted="20220101")
    item = parse_item(row, guideline_html(
        "건강보험심사평가원 공고 제2021-333호(2022.1.1. 진료분부터 적용)",
        "■ 공고번호(시행일자)<br>공고 제2021-333호(2022.1.1.)<br>삭제 안내"))
    failures = []
    assert link_guidelines([item], failures) == []
    assert failures[0]["reason"] == "삭제만 알리는 심사지침 게시물"


def test_renamed_criteria_link_both_pages():
    from drug_criteria.verify.coverage import link_renamed_criteria

    def benefit(item, revision, start, end):
        return {"item_id": item, "revision_id": revision, "kind": "operative", "valid_from": start, "valid_to": end,
                "page_path": f"criteria/{item}.html", "domain": "행위", "title_display": item}

    def drug(item, revision, start, end):
        return {"item_id": item, "revision_id": "1", "ledger_revision_id": revision, "kind": "operative",
                "valid_from": start, "valid_to": end}

    members = {("b:old", "r1"): benefit("b:old", "r1", "20230329", "20260501"),
               ("b:new", "r2"): benefit("b:new", "r2", "20260501", None)}
    dates = [drug("[1]old", "d1", "20220801", "20261101"), drug("[1]new", "d2", "20261101", None)]
    claims = [claim("mohw_benefit", "b:old", "2023-56", "20230329", "b:new", "20260501", "7"),
              claim("mohw_drug", "[1]old", "2022-184", "20220801", "[1]new", "20261101", "8")]
    paths = {"[1]old": "criteria/1-old.html", "[1]new": "criteria/1-new.html"}
    link_renamed_criteria(members, dates, paths, {"[1]old": "옛 이름", "[1]new": "새 이름"}, claims)
    old, new = members["b:old", "r1"], members["b:new", "r2"]
    assert old["successor"]["page_path"] == "criteria/b:new.html#revision-r2"
    assert new["predecessor"]["page_path"] == "criteria/b:old.html#revision-r1"
    assert dates[0]["successor"] == {"item_id": "[1]new", "revision_id": "d2", "domain": "약제",
                                     "page_path": "criteria/1-new.html#revision-d2", "title_display": "새 이름",
                                     "effective": "20261101"}
    assert dates[1]["predecessor"]["page_path"] == "criteria/1-old.html#revision-d1"
    dates[0]["valid_to"] = "20261001"
    del dates[0]["successor"], dates[1]["predecessor"]
    with pytest.raises(ValueError, match="이름 변경"):
        link_renamed_criteria({}, dates, paths, {"[1]old": "옛 이름", "[1]new": "새 이름"}, claims)
