import json
import os
import shutil
import sys

import pytest

from drug_criteria.sources.law import benefit as fetch
from drug_criteria.l1.mohw_benefit import consolidate, verify_revisions
from drug_criteria.l1.benefit_portal import parse_portal
from drug_criteria.storage.l1 import write_jsonl
from drug_criteria.sources.law.benefit import clean_attachment_url
from drug_criteria.infra.common import validate_credential_fields
from drug_criteria.parsing.benefit import instruction_targets, instructions_from, parse_comparison


@pytest.mark.parametrize("damage", [None, "hash", "truncated", "metadata", "invalid-json-type"])
def test_benefit_cli_collects_lineage_and_saves_one_version(tmp_path, monkeypatch, damage):
    import sys
    from hashlib import sha256
    from io import BytesIO
    from unittest.mock import Mock

    from pypdf import PdfWriter

    from drug_criteria.cli import fetch_law_benefit
    from drug_criteria.sources.law import drug

    item = {"행정규칙일련번호": "1234", "발령번호": "2024-1", "발령일자": "20240101",
            "시행일자": "20240101", "행정규칙명": fetch.RULE_NAME, "행정규칙ID": fetch.RULE_ID}
    related = {**item, "행정규칙일련번호": "1233", "행정규칙명": fetch.STEM}
    first = {"AdmRulSearch": {"totalCnt": 1, "admrul": item}}
    second = {"AdmRulSearch": {"totalCnt": 2, "admrul": [item, related]}}
    address = "https://www.law.go.kr/flDownload.do?flSeq=1"
    detail = {"AdmRulService": {"행정규칙기본정보": item, "첨부파일": {"첨부파일링크": address, "첨부파일명": "별지.pdf"}}}
    api = Mock(side_effect=[first, second, detail])
    output = BytesIO()
    pdf = PdfWriter()
    pdf.add_blank_page(width=100, height=100)
    pdf.write(output)
    payload = output.getvalue()
    download = Mock(return_value=(payload, {}))
    versions_path = tmp_path / "versions_benefit.json"
    lineage_path = tmp_path / "lineage_benefit.json"

    monkeypatch.setattr(fetch_law_benefit, "BENEFIT_VERSIONS", versions_path)
    monkeypatch.setattr(fetch_law_benefit, "BENEFIT_LINEAGE", lineage_path)
    monkeypatch.setattr(fetch, "BENEFIT_RAW", tmp_path / "raw_benefit")
    monkeypatch.setattr(fetch, "api_json", api)
    monkeypatch.setattr(fetch, "require_oc", lambda: "fixture")
    monkeypatch.setattr(drug, "require_oc", lambda: "fixture")
    monkeypatch.setattr(fetch.AttachmentRefresh, "reason", lambda *_: None)
    monkeypatch.setattr(fetch.time, "sleep", lambda seconds: None)
    monkeypatch.setattr(drug, "http_get", download)
    monkeypatch.setattr(sys, "argv", ["fetch_law_benefit", "--seq", "1234"])

    fetch_law_benefit.main()

    assert [call.args[0] for call in api.call_args_list] == [fetch.LIST_URL, fetch.LIST_URL, fetch.SVC_URL]
    assert [call.args[1].get("nw", call.args[1].get("ID")) for call in api.call_args_list] == [1, 2, "1234"]
    download.assert_called_once_with(address, conditional={}, include_validators=True)
    version, = json.loads(versions_path.read_text())
    assert version == drug.version_metadata(item)
    assert json.loads(lineage_path.read_text()) == [{**drug.version_metadata(related), "행정규칙ID": fetch.RULE_ID}]
    directory = fetch.version_dir(version)
    manifest_path = directory / "meta.json"
    assert fetch.completed_benefit_meta_valid(manifest_path, version)
    attachment, = json.loads(manifest_path.read_text())["attachments"]
    assert attachment["ordinal"] == 1
    assert attachment["sha256"] == sha256(payload).hexdigest()
    path = directory / attachment["stored_name"]
    assert path.read_bytes() == payload
    if damage == "hash":
        path.write_bytes(payload[:-1] + b"x")
    elif damage == "truncated":
        path.write_bytes(payload[:15])
    elif damage == "metadata":
        manifest = json.loads(manifest_path.read_text())
        manifest["version"]["발령일자"] = "20240201"
        manifest_path.write_text(json.dumps(manifest))
    elif damage == "invalid-json-type":
        manifest_path.write_text("[]")

    raw = directory.parent
    if damage:
        with pytest.raises(ValueError, match="검증"):
            fetch.fetch_version(version, offline=True)
        with pytest.raises(ValueError, match="검증"):
            list(fetch.benefit_publication_paths([version], raw))
        api.side_effect = RuntimeError("fixture upstream timeout")
        with pytest.raises(RuntimeError, match="fixture upstream timeout"):
            fetch.fetch_version(version)
        api.side_effect = [detail]
        assert fetch.fetch_version(version) == [attachment]
        assert api.call_count == 6
        assert download.call_count == (1 if damage == "metadata" else 2)
    else:
        api.side_effect = [first, second, detail, RuntimeError("fixture upstream timeout"),
                           RuntimeError("fixture upstream timeout")]
        fetch_law_benefit.main()
        assert api.call_count == 6
        with pytest.raises(RuntimeError, match="fixture upstream timeout"):
            fetch.fetch_version({**version, "발령번호": "2024-2", "행정규칙일련번호": "1235"})
        download.assert_called_once_with(address, conditional={}, include_validators=True)
    assert path.read_bytes() == payload
    assert list(fetch.benefit_publication_paths([version], raw)) == [manifest_path, path]


def test_benefit_http_timeout_has_bounded_backoff(monkeypatch):
    from drug_criteria.infra import common

    attempts, waits = [], []

    def timeout(_request, *, timeout):
        attempts.append(timeout)
        raise TimeoutError("fixture timeout")

    monkeypatch.setattr(common.urllib.request, "urlopen", timeout)
    monkeypatch.setattr(common.time, "sleep", waits.append)
    with pytest.raises(common.TransportError, match="응답 시간 초과"):
        common.api_json(fetch.SVC_URL, {"target": "admrul", "ID": "1234"})
    assert attempts == [common.HTTP_TIMEOUT_SECONDS] * 3
    assert waits == [2, 4]


def grid(rows):
    cells = []
    for row, anchors in enumerate(rows):
        for column, value, vertical, horizontal in anchors:
            cells.append({"row": row, "col": column, "text": value,
                          "rowSpan": vertical, "colSpan": horizontal})
    return {"index": 0, "rows": len(rows), "cols": 6, "cells": cells}


HEADER = [(0, "현 행", 1, 3), (3, "개 정", 1, 3)]
LABELS = [(i, label, 1, 1) for i, label in
          enumerate(["항목", "제목", "세부인정사항"] * 2)]
SECTION = [(0, "Ⅰ. 행위\n제2장 검사료", 1, 6)]


def notice(number, date, issued, entries):
    source = {"url": "https://www.law.go.kr/admRulInfoP.do?admRulSeq=1",
              "notice_no": number, "attachment_ordinal": 1}
    return {"version": {"시행일자": date, "발령일자": issued, "발령번호": number,
                        "행정규칙일련번호": number.replace("-", "")},
            "entries": [dict(entry, source=source) for entry in entries], "unplaced": []}


def test_merged_title_and_grouped_additions():
    table = grid([
        HEADER, LABELS, SECTION,
        [(0, "<신 설>", 3, 3), (3, "검사 A", 2, 1), (4, "검사 A 기준", 2, 1),
         (5, "첫째 규정", 1, 1)],
        [(5, "둘째 규정", 1, 1)],
        [(3, "검사 B", 1, 1), (4, "검사 B 기준", 1, 1), (5, "별도 규정", 1, 1)],
    ])
    entries, failures, rows, parsed = parse_comparison(table)
    assert not failures
    assert rows == parsed == 3
    assert [e["action"] for e in entries] == ["신설", "신설"]
    assert entries[0]["path"] == ["Ⅰ. 행위", "제2장 검사료"]
    assert entries[0]["new_text"] == "첫째 규정\n둘째 규정"
    assert entries[0]["locator"]["new"]["cells"] == [(3, 3), (3, 4), (3, 5), (4, 5)]


def test_comparison_continuation_keeps_body_cells_and_next_title():
    table = grid([
        HEADER, LABELS, SECTION,
        [(0, "누658 핵산증폭", 1, 1), (1, "검사 A의 급여기준", 1, 1), (2, "기존 본문", 1, 1),
         (3, "누658 핵산증폭", 1, 1), (4, "검사 A의 급여기준", 1, 1), (5, "개정 본문", 1, 1)],
        [(2, "기존 다음 문단", 1, 1), (5, "개정 다음 문단", 1, 1)],
        [(0, "다른 검사", 1, 1), (1, "검사 B의 급여기준", 1, 1), (2, "별도 기존 본문", 1, 1),
         (3, "다른 검사", 1, 1), (4, "검사 B의 급여기준", 1, 1), (5, "별도 개정 본문", 1, 1)],
    ])
    entries, failures, rows, parsed = parse_comparison(table)
    assert not failures and rows == parsed == 3
    first, second = entries
    assert first["new_text"] == "개정 본문\n개정 다음 문단"
    assert first["locator"]["new"]["rows"] == [3, 4]
    assert first["locator"]["new"]["cells"][-1] == (4, 5)
    assert second["new_text"] == "별도 개정 본문"
    instruction = {"text": "제2장 검사료 중 누-658 핵산증폭란을 다음과 같이 변경한다."}
    assert instruction_targets(instruction, entries) == [0]
    assert not instruction_targets(instruction, [first, first, second])


def test_rename_observed_prior_and_same_day_delete():
    rename = grid([HEADER, LABELS, SECTION, [
        (0, "검사 A", 1, 1), (1, "이전 기준", 1, 1), (2, "이전 본문", 1, 1),
        (3, "검사 A", 1, 1), (4, "새 기준", 1, 1), (5, "새 본문", 1, 1),
    ]])
    delete = grid([HEADER, LABELS, SECTION, [
        (0, "검사 A", 1, 1), (1, "새 기준", 1, 1), (2, "새 본문", 1, 1),
        (3, "검사 A", 1, 1), (4, "<삭제>", 1, 1), (5, "<삭제>", 1, 1),
    ]])
    revisions, issues = consolidate([
        notice("2026-11", "20261201", "20261130", parse_comparison(delete)[0]),
        notice("2026-9", "20261201", "20261130", parse_comparison(rename)[0]),
    ])
    assert len(revisions) == 2 and len(issues) == 1
    before, after = revisions
    assert before["item_id"] == after["item_id"]
    assert before["valid_from"] is None and before["valid_to"] == after["valid_from"]
    assert before["source"]["observed_prior_text"] and before["text"] == "이전 본문"
    assert before["source"]["start_unknown"]
    assert issues[0]["replacement_source"]["notice_no"] == "2026-11"
    assert after["supersedes"] == before["revision_id"]
    assert after["status"] == "deleted" and after["text"] == ""


def test_partial_change_and_instruction_boundary():
    text = ("라. 참고 신·구조문 대비표\n고시 일부를 다음과 같이 개정한다.\n"
            "검사 A 기준을 다음과 같이 변경한다.\n부   칙\n이 고시는 12월 1일부터 시행한다.")
    assert instructions_from(text) == [{"ordinal": 1, "text": "검사 A 기준을 다음과 같이 변경한다."}]
    partial = grid([HEADER, LABELS, SECTION, [
        (0, "검사 A", 1, 1), (1, "검사 A 기준", 1, 1), (2, "가. <생략>\n나. 기존", 1, 1),
        (3, "검사 A", 1, 1), (4, "검사 A 기준", 1, 1), (5, "가. <현행과 같음>\n나. 개정", 1, 1),
    ]])
    entries, failures, _, _ = parse_comparison(partial)
    assert not failures
    observations = []
    records, issues = consolidate([notice("2026-3", "20261201", "20261130", entries)],
                                  observations=observations)
    assert len(records) == 1 and records[0]["source"]["partial"]
    assert records[0]["valid_from"] is None and records[0]["source"]["start_unknown"]
    assert records[0]["valid_to"] is None and records[0]["source"]["end_unknown"]
    assert records[0]["source"]["unverified_from"] == "20261201"
    candidate, = observations
    assert candidate["valid_from"] == "20261201" and candidate["action"] == "변경"
    assert candidate["source"]["unresolved"] and candidate["text"].endswith("나. 개정")
    assert len(issues) == 1

    with pytest.raises(ValueError, match="후속 개정 없이 종료"):
        verify_revisions([dict(records[0], valid_to="20261201")])


def change(old_item, new_item, old, new, title="검사 A 기준"):
    rows = [(0, old_item, 1, 1), (1, title, 1, 1), (2, old, 1, 1)]
    rows += [(3, new_item, 1, 1), (4, title, 1, 1), (5, new, 1, 1)]
    entries, failures, _, _ = parse_comparison(grid([HEADER, LABELS, SECTION, rows]))
    assert not failures
    return entries


@pytest.mark.parametrize(("clause", "range_text", "verified"), [
    ("나.", "2. 급여대상 및 횟수를 초과하는 경우 비급여 함.\n\n", True),
    ("나.", "", False),
    ("다.", "2. 급여대상 및 횟수를 초과하는 경우 비급여 함.\n\n", False),
])
def test_2026_144_restores_adjacent_omissions_from_prior_notice(clause, range_text, verified):
    old_title = "자658 ‘주’의 필터형 뇌색전 방어기구 거치술 급여기준"
    new_title = "자658주1 필터형 뇌색전 방어기구 거치술 급여기준"
    intro = "1. 본인부담률 80%로 적용함.\n 가. 급여대상\n"
    old = intro + "  3) 수술 불가능하다고 판단한 환자"
    new = intro + ("  3) 심장통합진료팀 전원이 시술의 필요성에 동의한 경우*\n"
                   "   * 세부인정사항란의 마. 적용. 단, 마. 5)의 재논의의 경우는 해당하지 않음.")
    retained = (f"\n {clause} 급여 횟수는 최초 시행 시 1회 인정함.\n\n"
                f"{range_text}3. 기구와 GUIDE WIRE는 각 1개씩 별도 산정함.")
    prior = notice("2025-23", "20250201", "20250131", parse_comparison(grid([
        HEADER, LABELS, SECTION,
        [(0, "<신설>", 1, 3), (3, "", 1, 1), (4, old_title, 1, 1), (5, old + retained, 1, 1)],
    ]))[0])
    amended = notice("2026-144", "20260706", "20260703", parse_comparison(grid([
        HEADER, LABELS, SECTION,
        [(0, "", 1, 1), (1, old_title, 1, 1), (2, old + "\n 나. <생략>\n\n2.~3. <생략>", 1, 1),
         (3, "", 1, 1), (4, new_title, 1, 1),
         (5, new + "\n 나. <현행과 같음>\n\n2.~3. <현행과 같음>", 1, 1)],
    ]))[0])
    baseline, = consolidate([prior])[0]
    rows, issues = consolidate([prior, amended])
    assert rows[0]["revision_id"] == baseline["revision_id"]
    if verified:
        before, after = rows
        assert not issues
        assert before["valid_to"] == after["valid_from"] == "20260706"
        assert before["item_id"] == after["item_id"]
        assert after["text"] == new + retained
        assert after["source"]["patch_method"] == "prior_clauses"
        assert after["source"]["clause_evidence"]["notice_no"] == "2025-23"
    else:
        assert len(rows) == len(issues) == 1
        assert rows[0]["source"]["unverified_from"] == "20260706"


def test_2024_159_alias_and_clauses_continue_until_2026_234_deletion():
    first, new_item = "다277 검사", "다277가 검사"
    old_text = "가. 대상: 검사 A\n나. 다277로 산정하고, 별도 약제 기준을 적용함."
    new_text = "가. 대상: 검사 A\n나. 다277가로 산정하고, 별도 약제 기준을 적용함."
    create = grid([HEADER, LABELS, SECTION, [
        (0, "<신설>", 1, 3), (3, first, 1, 1), (4, "검사 A 기준", 1, 1), (5, old_text, 1, 1),
    ]])
    delete = grid([HEADER, LABELS, SECTION, [
        (0, new_item, 1, 1), (1, "검사 A 기준", 1, 1), (2, new_text, 1, 1), (3, "<삭제>", 1, 3),
    ]])
    amendment = change(first, new_item, "가. <생 략>\n나. 다277로 산정하고, 【생 략】",
                       "가. 〈현행과 같음〉\n나. 다277가로 산정하고, [현행과 동일]")
    revisions, issues = consolidate([
        notice("2021-266", "20211101", "20211028", parse_comparison(create)[0]),
        notice("2024-159", "20240801", "20240730", amendment),
        notice("2026-234", "20261112", "20261112", parse_comparison(delete)[0]),
    ])
    assert not issues and len({record["item_id"] for record in revisions}) == 1
    assert [(r["valid_from"], r["valid_to"], r["action"]) for r in revisions] == [
        ("20211101", "20240801", "신설"), ("20240801", "20261112", "변경"),
        ("20261112", None, "삭제"),
    ]
    assert revisions[1]["source"]["item"] == new_item
    assert revisions[1]["text"] == new_text and revisions[2]["text"] == ""


def test_2022_134_reference_and_numbered_range_from_portal_baseline():
    title = "호스피스 제출"
    old = "가. [별표 1]에 따름.\n1)~3) <생 략>\n나. 보존"
    new = "가. [별표 2]에 따름.\n1)~3) <현행과 동일>\n나. 보존"
    rows = change("일반사항", "일반사항", old, new, title)
    popup = {
        "id": "20211229/0002/6", "list_title": title, "basis": "고시 제2021-342호(행위)",
        "category": "행위", "row": 5, "mtgHmeDd": "20211229",
        "url": "https://www.hira.or.kr/popup?sno=6",
    }
    html = ("<div class='title'>호스피스 제출</div><div class='view'>"
            "☞ 고시 제2022-134호(2022.5.31.시행)으로 변경<br>----------------<br>"
            "가. [별표 1]에 따름.<br>1) 첫째<br>2) 둘째<br>3) 셋째<br>나. 보존<br>"
            "(고시 제2021-342호, 2022.1.1. 시행)</div>")
    baseline = parse_portal(popup, html.encode(), {})
    assert baseline["effective"] == "20220101" and baseline["source"]["issued"] is None
    legacy = html.replace("(고시 제2021-342호, 2022.1.1. 시행)", "※ 시행일: 2022.1.1.")
    assert parse_portal(popup, legacy.encode(), {})["text"] == baseline["text"]
    assert parse_portal(popup, legacy.encode(), {})["effective"] == "20220101"
    audit = []
    document = notice("2022-134", "20220531", "20220531", rows)
    document["instructions"] = instructions_from(
        "일부를 다음과 같이 개정한다. 호스피스 제출을 다음과 같이 변경한다.")
    revisions, issues = consolidate([document], [baseline], audit=audit)
    assert not issues and [r["action"] for r in revisions] == ["baseline", "변경"]
    assert revisions[0]["valid_to"] == revisions[1]["valid_from"] == "20220531"
    assert revisions[1]["text"] == "가. [별표 2]에 따름.\n1) 첫째\n2) 둘째\n3) 셋째\n나. 보존"
    assert revisions[1]["source"]["clause_evidence"]["notice_no"] == "2021-342"
    assert audit[0]["instructions"][0]["target_entries"] == [0]
    assert audit[0]["targets"][0]["outcome"] == "applied"


def test_portal_prior_section_does_not_override_current_body_or_effective_date():
    row = {
        "id": "20220601/0001/1", "list_title": "검사 기준", "basis": "고시 제2022-134호(행위)",
        "category": "행위", "row": 1, "mtgHmeDd": "20220529",
        "url": "https://www.hira.or.kr/popup?sno=1",
    }
    html = (
        "<div class='title'>검사 기준</div><div class='view'>현재 기준 본문<br>"
        "■ 시행일자: 2022.5.31. 진료분부터<br>■ 변경 전 고시내용<br>"
        "■ 고시 개정 전체내용<br>종전 기준 본문<br>※ 시행일: 2022.1.1.</div>"
    )
    parsed = parse_portal(row, html.encode(), {})
    assert parsed["text"] == "현재 기준 본문"
    assert parsed["effective"] == "20220531"
    assert parsed["source"]["date_basis"] == "portal_effective"
    assert parsed["source"]["posted"] == "20220529"
    assert parsed["source"]["issued"] is None
    assert not parsed["source"].get("partial")


def test_portal_resume_skips_cached_rows_and_rate_limits_retries(tmp_path, monkeypatch):
    rows = [{"id": f"20220601/000{number}/1", "url": f"https://www.hira.or.kr/popup?sno={number}"}
            for number in (1, 2, 3)]
    monkeypatch.setattr(fetch, "PORTAL_CACHE", tmp_path)
    monkeypatch.setattr(fetch, "portal_inventory", lambda: rows)
    fetch.portal_path(rows[0]).write_bytes(b"existing cache")
    now = 100.0
    requests = []
    valid = b"<div class='title'>Title</div><div class='view'>Body</div>"

    def sleep(seconds):
        nonlocal now
        now += seconds

    def get(url, *, retries):
        assert retries == 1
        requests.append((url, now))
        if url == rows[2]["url"]:
            raise RuntimeError("GET failed")
        return valid if len(requests) == 2 else b"<html>Incomplete response</html>"

    monkeypatch.setattr(fetch.time, "monotonic", lambda: now)
    monkeypatch.setattr(fetch.time, "sleep", sleep)
    monkeypatch.setattr(fetch, "http_get", get)

    with pytest.raises(SystemExit, match="실패 1건"):
        fetch.fetch_portal()
    assert [url for url, _ in requests] == [rows[1]["url"]] * 2 + [rows[2]["url"]] * 2
    assert all(later - earlier >= 1 for (_, earlier), (_, later) in zip(requests, requests[1:]))
    assert fetch.portal_path(rows[0]).read_bytes() == b"existing cache"
    assert fetch.portal_path(rows[1]).read_bytes() == valid
    assert not fetch.portal_path(rows[2]).exists()
    assert [entry["id"] for entry in json.loads((tmp_path / "failures.json").read_text())] == [rows[2]["id"]]


def test_same_day_unresolved_rename_preserves_both_sources():
    facts = change("검사 A", "검사 A", "종전", "확정")
    tentative = change("검사 A", "검사 B", "일치하지 않는 본문", "가. <생략>\n나. 수정")
    observations = []
    revisions, issues = consolidate([
        notice("2026-2", "20261201", "20261130", tentative),
        notice("2026-1", "20261201", "20261130", facts),
    ], observations=observations)
    assert revisions[-1]["text"] == "확정" and revisions[-1]["valid_to"] is None
    assert revisions[-1]["source"]["unverified_from"] == "20261201"
    assert observations[0]["source"]["notice_no"] == "2026-2"
    assert observations[0]["source"]["previous_verified_or_observed"]["notice_no"] == "2026-1"
    assert issues[0]["source"]["item"] == "검사 B"


def test_nested_credential_urls_fail_before_persistence(tmp_path):
    assert clean_attachment_url("https://example.org/popup?item=1&data_go_key=test") == (
        "https://example.org/popup?item=1")
    output = tmp_path / "benefit.jsonl"
    output.write_text("기존 자료\n")
    with pytest.raises(ValueError, match="인증정보"):
        write_jsonl(output, [{"source": {"clause_evidence": {
            "url": "https://example.org/popup?item=1&%73erviceKey=test"}}}])
    assert output.read_text() == "기존 자료\n"
    validate_credential_fields('<script>//]]></script><a href="popup.do?item=1">원문</a>')
    with pytest.raises(ValueError, match="인증정보"):
        validate_credential_fields('<a href="popup.do?item=1&amp;%73erviceKey=test">원문</a>')


def test_portal_match_skips_empty_comparison_section():
    entries = change("검사 A", "검사 A", "이전 본문", "새 본문")
    entries[0]["old_identity"]["path"] = []
    document = notice("2026-3", "20261201", "20261130", entries)
    row = {"id": "20261201/0001/3", "title": "검사 A 기준", "category": "행위",
           "effective": "20261201", "successors": [], "text": "새 본문",
           "source": {"notice_no": "2026-3"}}
    revisions, issues = consolidate([document], [row])
    assert not issues
    prior, confirmed = revisions
    assert prior["source"]["identity_unknown"] and prior["source"]["partial"]
    assert confirmed["path"] == ["Ⅰ. 행위", "제2장 검사료"]
    assert confirmed["valid_from"] == "20261201"


@pytest.fixture(scope="module")
def benefit_notices():
    from drug_criteria.contracts.research_paths import BENEFIT_VERSIONS
    from drug_criteria.l1.benefit_inputs import parse_notice

    if not BENEFIT_VERSIONS.is_file():
        pytest.skip("보험급여 연혁 캐시 없음")
    if not shutil.which(os.environ.get("RHWP_BIN", "rhwp")):
        pytest.skip("rhwp 실행 파일 없음")
    versions = {row["발령번호"]: row for row in json.loads(BENEFIT_VERSIONS.read_text())}
    numbers = ("2023-98", "2024-107", "2023-235", "2021-342", "2026-204",
               "2020-163", "2023-102", "2020-330", "2021-21", "2022-283",
               "2023-200", "2026-196")
    if any(number not in versions or not (fetch.version_dir(versions[number]) / "meta.json").is_file()
           for number in numbers):
        pytest.skip("보험급여 원본 고시 캐시 없음")
    return {number: parse_notice(versions[number]) for number in numbers}


@pytest.fixture(scope="module")
def benefit_popups(benefit_notices):
    versions = {number: document["version"] for number, document in benefit_notices.items()}
    path = fetch.PORTAL_CACHE / "inventory.json"
    if not path.is_file():
        pytest.skip("보험급여 HIRA 팝업 목록 캐시 없음")
    inventory = json.loads(path.read_text())
    required = {"20230531/0006/2", "20261001/0001/4"}
    rows = {row["id"]: row for row in inventory if row["id"] in required}
    if rows.keys() != required or any(not fetch.portal_path(row).is_file() for row in rows.values()):
        pytest.skip("보험급여 HIRA 팝업 원본 캐시 없음")
    return {key: parse_portal(row, fetch.portal_path(row).read_bytes(), versions) for key, row in rows.items()}


def test_acumen_operative_annex_closes_copayment_revision(benefit_notices):
    revisions, _ = consolidate([benefit_notices["2023-98"], benefit_notices["2024-107"]])
    prior, current = [row for row in revisions
                      if row["item_id"] == "mohw_benefit:17b7534fd2ef4869ad2ed3c6"]
    assert prior["source"]["notice_no"] == "2023-98"
    assert prior["valid_to"] == current["valid_from"] == "20240701"
    assert "50%" in prior["text"]
    assert "50%" not in current["text"] and "본인부담률" not in current["text"]
    assert "저혈압 예측 지표" in current["text"]
    assert current["source"]["attachment_ordinal"] == 3
    assert current["source"]["clause_evidence"]["locator"]["table"] == 1


def test_2023_235_operative_default_and_deferred_icu_clause(benefit_notices):
    from drug_criteria.l1.benefit_patch import clause_span

    document = benefit_notices["2023-235"]
    assert [(rule["default"], rule["effective"]) for rule in document["effective_rules"]] == [
        (True, "20240101"), (False, "20270101"),
    ]
    revisions, _ = consolidate([document])
    overnight, = [row for row in revisions if "외박" in row["title"] and row["action"] == "변경"]
    assert overnight["valid_from"] == "20240101"
    assert overnight["source"]["attachment_ordinal"] == 1
    before, after = [row for row in revisions if "중환자실전담의·전담전문의급여기준" == "".join(row["title"].split())]
    assert (before["valid_from"], before["valid_to"], after["valid_from"]) == (
        "20240101", "20270101", "20270101",
    )
    start, end = clause_span(after["text"], ("1.", "다.", "1)"))
    assert "자격인정" in after["text"][start:end]
    assert before["text"] == (after["text"][:start] + after["text"][end:]).strip()


def test_title_candidate_stays_an_observation_and_cannot_supply_baseline():
    from drug_criteria.l1.benefit_portal import TITLE_CANDIDATE, portal_evidence

    document = notice("2026-2", "20261201", "20261130",
                      change("검사 A", "검사 A", "가. 존치\n나. 종전", "가. <생략>\n나. 변경"))
    row = {"id": "20251201/0001/1", "title": "검사 A 기준", "category": "행위",
           "effective": "20251201", "text": "가. 존치\n나. 종전", "successors": [],
           "source": {"notice_no": "2025-1"}}
    assignments, _ = portal_evidence([document], [row])
    assert next(iter(assignments.values()))[0]["source"]["evidence_grade"] == TITLE_CANDIDATE
    observations = []
    revisions, _ = consolidate([document], [row], observations=observations)
    assert revisions[0]["valid_from"] is None
    assert any(obs["source"].get("evidence_grade") == TITLE_CANDIDATE for obs in observations)


def test_later_portal_candidate_leaves_open_tail_unflagged():
    document = notice("2026-2", "20261201", "20261130",
                      change("검사 A", "검사 A", "종전 본문", "변경 본문"))
    popup = {"id": "20270101/0001/1", "title": "검사 A 기준", "category": "행위",
             "effective": "20270101", "text": "후속 본문", "successors": [],
             "source": {"notice_no": "2026-3"}}
    audit = []
    revisions, _ = consolidate([document], [popup], reconciliation=audit)
    tail = revisions[-1]
    assert tail["valid_to"] is None and "end_unknown" not in tail["source"]
    assert "unverified_from" not in tail["source"]
    assert (audit[0]["outcome"], audit[0]["effective"]) == ("review_lead", "20270101")


def test_2026_204_hospice_replacement_keeps_prior_identity(benefit_notices):
    revisions, _ = consolidate([benefit_notices["2021-342"], benefit_notices["2026-204"]])
    history = [row for row in revisions if "가정형호스피스전문기관세부인력기준" == "".join(row["title"].split())]
    prior, current = history
    assert prior["item_id"] == current["item_id"]
    assert prior["valid_to"] == current["valid_from"] == "20261001"
    assert "방문간호에 관한 업무에 3년 이상" in current["text"]


def test_2023_102_spect_uses_complete_operative_risk_table(benefit_notices, benefit_popups):
    from drug_criteria.l1.benefit_patch import operative_annex_matches

    document = benefit_notices["2023-102"]
    popup = benefit_popups["20230531/0006/2"]
    reconciliation = []
    revisions, _ = consolidate([benefit_notices["2020-163"], document], [popup],
                               reconciliation=reconciliation)
    predecessor, current = [row for row in revisions
                            if row["item_id"] == "mohw_benefit:10464febf01b52575f6af49b"][-2:]
    assert predecessor["revision_id"] == "867d4db2ae50d3fd"
    assert predecessor["valid_to"] == current["valid_from"] == popup["effective"] == "20230601"
    assert "end_unknown" not in predecessor["source"]
    entry, = [entry for entry in document["entries"] if entry["locator"]["comparison"]["rows"] == [15, 15]
              and entry["locator"]["comparison"]["table"] == 27]
    assert current["text"] == entry["operative_text"]
    assert current["source"]["clause_evidence"]["locator"]["table"] == 6
    assert "나. 심혈관 위험인자가 3개 이상인 경우" in current["text"]
    assert "비뇨의학과적 major 수술" in current["text"]
    assert not operative_annex_matches(entry, current["text"].replace("비뇨의학과적 major", "비뇨기과적 major"))
    assert not operative_annex_matches(entry, current["text"].replace("나. 심혈관 위험인자가", "다. 심혈관 위험인자가"))
    event, = [event for event in reconciliation if event["id"] == popup["id"]]
    assert event["outcome"] == "review_lead" and event["date_notice_coincidence"]


def test_2023_200_emergency_annex_removes_only_printed_billing_parenthesis(benefit_notices):
    from drug_criteria.l1.benefit_patch import operative_annex_matches

    numbers = ("2020-330", "2021-21", "2022-283", "2023-200")
    revisions, _ = consolidate([benefit_notices[number] for number in numbers])
    predecessor, current = [row for row in revisions
                            if row["item_id"] == "mohw_benefit:f9cc4c7e28acfec3f347a655"][-2:]
    assert predecessor["revision_id"] == "090459303c763e25"
    assert predecessor["valid_to"] == current["valid_from"] == "20231101"
    assert "end_unknown" not in predecessor["source"]
    entry, = [entry for entry in benefit_notices["2023-200"]["entries"] if
              entry["locator"]["comparison"]["table"] == 1 and entry["locator"]["comparison"]["rows"] == [3, 3]]
    assert current["text"] == entry["operative_text"]
    assert current["source"]["clause_evidence"]["locator"]["table"] == 0
    assert "VA200~VA820" in predecessor["text"] and "VA200~VA820" not in current["text"]
    assert "제26호 서식" in current["text"] and "소정점수의 90%" in current["text"]
    assert not operative_annex_matches(dict(entry, old_text=entry["old_text"].replace("(코드 VA200~VA820)", "")),
                                       current["text"])


def test_2020_330_deferred_emergency_clause_preserves_2021_21_substitution(benefit_notices):
    from drug_criteria.l1.benefit_patch import clause_span

    audit, observations = [], []
    numbers = ("2020-330", "2021-21", "2022-283")
    revisions, _ = consolidate([benefit_notices[number] for number in numbers],
                               observations=observations, audit=audit)
    history = [row for row in revisions if row["item_id"] == "mohw_benefit:f9cc4c7e28acfec3f347a655"]
    initial, form_change, deferred, successor = history[-4:]
    assert initial["revision_id"] == "1b7d0a6c6f86e6c0"
    assert [row["valid_from"] for row in history[-4:]] == ["20210101", "20210201", "20220101", "20221222"]
    for previous, row in zip(history[-4:], history[-3:]):
        assert previous["valid_to"] == row["valid_from"]
        assert row["supersedes"] == previous["revision_id"]
    assert all("end_unknown" not in row["source"] for row in history[-4:])
    assert "제20호 서식" in initial["text"] and "제26호 서식" in form_change["text"]
    assert form_change["source"]["locator"]["comparison"]["rows"] == [36, 36]
    assert "90%" not in initial["text"] and "90%" not in form_change["text"]
    begin, end = clause_span(deferred["text"], ("3.",))
    assert "소정점수의 90%" in deferred["text"][begin:end]
    assert form_change["text"] == (deferred["text"][:begin] + deferred["text"][end:]).strip()
    merged = deferred["source"]["merged_source"]
    assert (merged["revision_id"], merged["notice_no"], merged["valid_from"]) == (
        form_change["revision_id"], "2021-21", "20210201")
    assert merged["locator"]["comparison"]["rows"] == [36, 36]
    assert deferred["source"]["notice_no"] == "2020-330"
    assert "소정점수의 90%" in successor["text"]
    event, = [target["deferred"] for target in audit[0]["targets"] if "deferred" in target]
    assert event["outcome"] == "applied" and event["revision_id"] == deferred["revision_id"]
    assert event["source"]["locator"]["comparison"]["rows"] == [21, 23]
    assert not any(row["revision_id"] == "e0fb38e134378e28" for row in observations)


def test_deferred_clause_keeps_its_date_when_intervening_text_cannot_be_merged(benefit_notices):
    intervening = benefit_notices["2021-21"]
    entries = [dict(entry, old_text=entry["old_text"].replace("제20호 서식", "제21호 서식"))
               if entry["locator"]["comparison"]["table"] == 15
               and entry["locator"]["comparison"]["rows"] == [36, 36] else entry
               for entry in intervening["entries"]]
    observations, audit = [], []
    consolidate([benefit_notices["2020-330"], dict(intervening, entries=entries)],
                observations=observations, audit=audit)
    event, = [target["deferred"] for target in audit[0]["targets"] if "deferred" in target]
    assert (event["effective"], event["outcome"], event["clause"]) == ("20220101", "clause_only", ["3."])
    observation, = [row for row in observations if row["revision_id"] == event["revision_id"]]
    assert observation["source"]["observation_kind"] == "deferred_clause"
    assert observation["text"] == event["text"]
    assert "소정점수의 90%" in observation["text"] and "서식" not in observation["text"]


def test_2026_196_wheelchair_popup_is_a_coincidence_and_unlinked_end_is_open(benefit_notices, benefit_popups):
    popup = benefit_popups["20261001/0001/4"]
    observations, reconciliation = [], []
    revisions, _ = consolidate([benefit_notices["2026-196"]], [popup],
                               observations=observations, reconciliation=reconciliation)
    event, = reconciliation
    assert event["revision_id"] == "2cef52df0ace03a3"
    assert event["evidence_grade"] == "title_category_candidate"
    assert event["outcome"] == "review_lead" and event["date_notice_coincidence"]
    revision, = [row for row in revisions if row["revision_id"] == event["revision_id"]]
    assert "end_unknown" not in revision["source"]
    unlinked, = [row for row in observations if row["source"].get("locator", {}).get("popup_id") == popup["id"]]
    assert unlinked["source"]["identity_unknown"] and unlinked["source"]["observation_kind"] == "portal_unlinked"
    assert unlinked["valid_to"] is None and "end_unknown" not in unlinked["source"]


def test_completed_benefit_cache_keeps_spreadsheet_companion(tmp_path, monkeypatch):
    from hashlib import sha256
    from zipfile import ZipFile

    from drug_criteria.sources.law.drug import completed_meta_valid

    version = {
        "행정규칙일련번호": "123",
        "시행일자": "20200101",
        "발령일자": "20191231",
        "발령번호": "2019-1",
        "행정규칙명": fetch.RULE_NAME,
    }
    directory = tmp_path / "20200101_2019-1"
    directory.mkdir()
    monkeypatch.setattr(fetch, "BENEFIT_RAW", tmp_path)
    name = "신구조문대비표.xlsx"
    path = directory / name
    with ZipFile(path, "w") as archive:
        archive.writestr("xl/workbook.xml", "<workbook/>")
    payload = path.read_bytes()
    attachments = [{
        "ordinal": 1, "source_url": "https://www.law.go.kr/attachment/1",
        "original_name": name, "stored_name": name, "format": "xlsx",
        "role": "comparison", "size": len(payload), "sha256": sha256(payload).hexdigest(),
        "status": "complete",
    }]
    manifest = directory / "meta.json"
    manifest.write_text(json.dumps({
        "schema_version": 1, "complete": True, "version": version, "attachments": attachments,
    }), encoding="utf-8")
    assert not completed_meta_valid(manifest, version)
    assert fetch.fetch_version(version, offline=True) == attachments

    path.write_bytes(payload + b"changed")
    with pytest.raises(ValueError, match="캐시"):
        fetch.fetch_version(version, offline=True)


@pytest.mark.parametrize("defect", ["partial", "total-change", "duplicate"])
def test_benefit_rejects_incomplete_list(monkeypatch, defect):
    def item(seq):
        return {"행정규칙일련번호": str(seq), "행정규칙ID": fetch.RULE_ID,
                "행정규칙명": fetch.RULE_NAME, "발령번호": f"2026-{seq}",
                "시행일자": "20261201", "발령일자": "20261130"}

    first = [item(seq) for seq in range(1, 101)]
    pages = {1: (101, first), 2: (101, [item(101)])}
    if defect == "partial":
        pages[1] = (101, first[:-1])
    elif defect == "total-change":
        pages[2] = (100, [])
    else:
        pages[2] = (101, [item(100)])

    def request(_url, params):
        total, items = pages[params["page"]]
        return {"AdmRulSearch": {"totalCnt": total, "admrul": items}}

    monkeypatch.setattr(fetch, "require_oc", lambda: "fixture")
    monkeypatch.setattr(sys.modules[fetch.list_search_items.__module__], "require_oc", lambda: "fixture")
    monkeypatch.setattr(fetch, "paused_json", request)
    with pytest.raises(ValueError):
        fetch.list_versions()


def test_benefit_rejects_unreviewed_lineage_loss(monkeypatch):
    previous = [{"행정규칙일련번호": "41"}, {"행정규칙일련번호": "42"}]
    related = [{"행정규칙일련번호": "42", "행정규칙ID": "73", "행정규칙명": "별도 고시"}]
    with pytest.raises(ValueError, match="42"):
        fetch.verify_lineage(previous, previous[:1], related)
    monkeypatch.setitem(fetch.REVIEWED_LINEAGE_REMOVALS, "42", ("73", "별도 고시"))
    with pytest.raises(ValueError, match="42"):
        fetch.verify_lineage(previous, previous[:1], [])
    fetch.verify_lineage(previous, previous[:1], related)


def test_benefit_reuses_unchanged_list_and_refetches_changed_list(tmp_path, monkeypatch):
    from io import BytesIO
    from unittest.mock import Mock

    from pypdf import PdfWriter

    from drug_criteria.sources.law import drug

    version = {"행정규칙일련번호": "42", "발령번호": "2026-42", "시행일자": "20261201",
               "발령일자": "20261130", "행정규칙명": fetch.RULE_NAME}

    def attachment(ordinal, seq, name=None):
        return ordinal, f"https://www.law.go.kr/flDownload.do?flSeq={seq}", name or f"별지 {ordinal}.pdf"

    first = [attachment(i, i) for i in range(1, 6)]
    details = Mock(return_value=first)
    output = BytesIO()
    writer = PdfWriter()
    writer.add_blank_page(width=100, height=100)
    writer.write(output)
    download = Mock(return_value=(output.getvalue(), {"If-None-Match": '"old"'}))
    monkeypatch.setattr(fetch, "BENEFIT_RAW", tmp_path)
    monkeypatch.setattr(fetch, "detail_attachments", details)
    monkeypatch.setattr(drug, "http_get", download)
    monkeypatch.setattr(fetch.time, "sleep", lambda seconds: None)

    monkeypatch.setattr(fetch.AttachmentRefresh, "reason", lambda *_: None)
    before = fetch.fetch_version(version)
    download.reset_mock()
    assert fetch.fetch_version(version) == before
    assert details.call_count == 2
    download.assert_not_called()

    directory = fetch.version_dir(version)
    (directory / before[2]["stored_name"]).unlink()
    meta_path = directory / "meta.json"
    manifest = json.loads(meta_path.read_text())
    manifest["attachments"].pop(3)
    meta_path.write_text(json.dumps(manifest))
    details.return_value = [first[0], attachment(2, 22), *first[2:], attachment(6, 6)]
    download.return_value = (output.getvalue(), {"If-None-Match": '"new"'})
    updated = fetch.fetch_version(version)
    assert [call.args[0] for call in download.call_args_list] == [pair[1] for pair in details.return_value]
    assert all(call.kwargs["conditional"] == {} for call in download.call_args_list)
    assert updated[0] == {**before[0], "validators": {"If-None-Match": '"new"'}}
    assert json.loads(meta_path.read_text())["attachments"] == updated
    assert [item["ordinal"] for item in updated] == [1, 2, 3, 4, 5, 6]
    assert list(fetch.benefit_publication_paths([version], tmp_path)) == [
        meta_path, *(directory / item["stored_name"] for item in updated)
    ]


def test_reviewed_instruction_placements_name_their_criterion():
    from drug_criteria.contracts.research_paths import BENEFIT_VERSIONS
    from drug_criteria.l1.benefit_inputs import parse_notice

    if not BENEFIT_VERSIONS.is_file() or not shutil.which(os.environ.get("RHWP_BIN", "rhwp")):
        pytest.skip("보험급여 연혁 캐시 또는 rhwp 없음")
    versions = {row["발령번호"]: row for row in json.loads(BENEFIT_VERSIONS.read_text())}
    if any(number not in versions or not (fetch.version_dir(versions[number]) / "meta.json").is_file()
           for number in ("2026-247", "2026-248")):
        pytest.skip("보험급여 원본 고시 캐시 없음")
    first, second = (parse_notice(versions[number]) for number in ("2026-247", "2026-248"))
    assert [(item["ordinal"], item["target_entries"]) for item in first["instructions"]] == [(1, [0]), (2, [1])]
    placed = {item["ordinal"]: item for item in second["instructions"]}
    assert placed[11]["target_entries"] == [6]
    assert placed[13]["target_entries"] == []
    assert placed[13]["reviewed_outside"]["part"] == "별지 제41호 서식"
    assert not [issue for notice in (first, second) for issue in notice["unplaced"]
                if issue["reason"] == "개정 지시문을 대비표 항목과 연결할 수 없음"]
