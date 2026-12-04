from types import SimpleNamespace

import pytest

from drug_criteria.sources.hira.boards import attachments, board_rows
from drug_criteria.sources.hira.guideline import guideline_rows
from drug_criteria.contracts.hira_records import sha256
from drug_criteria.contracts.research_paths import L1_ITEMS, HIRA_RAW
from drug_criteria.l1.hira_records import record, timeline
from drug_criteria.storage.l1 import write_jsonl
from drug_criteria.l1.hira_guideline import parse_item
from drug_criteria.parsing.hira_onc import CHAPTER, INSTITUTION_CLAUSE, compact, header_columns, hwp_grid, row_key, structured_changes
from drug_criteria.l1.hira_onc_changes import amendment_target, apply_change, apply_institution_change
from drug_criteria.parsing.hira_onc_history import COMPILATION
from drug_criteria.parsing.hira_onc_pdf import pdf_fields


def test_listing_and_attachment_roles():
    board = """
        <tr><td class="col-num2">제 2026-10호</td><td class="col-tit">
        <a href="?pgmid=X&amp;brdBltNo=123">항암요법</a></td>
        <td class="col-date">2026-01-28</td><td class="col-depart">2026.2.1.</td></tr>
        <li><i class="icon-file-hwp"></i>공고전문_20260201
        <a onclick="downLoadBbs('2','123','6','49');">첨부파일 다운로드</a></li>
        <li><i class="icon-file-pdf"></i>주요공고개정내역
        <a onclick="downLoadBbs('3','123','6','49');">첨부파일 다운로드</a></li>
    """
    row, = tuple(board_rows(board))
    assert (row["id"], row["notice_no"], row["posted"], row["listed_date"]) == (
        "123", "2026-10", "20260128", "20260201"
    )
    full, amendment = attachments(board)
    assert full["role"] == "full"
    assert "&apndBrdBltNo=123" in full["url"]
    assert amendment["role"] == "amendment"
    assert amendment["hint"] == "pdf"


def test_guideline_category_and_item_id():
    template = """
        <tr><td class="col-gubun">{category}</td><td class="col-num2">공고 제2026-3호</td>
        <td class="col-tit"><a onclick="viewInsuAdtCrtr(1, '20260101', '5', '0003', '1')">항목</a></td>
        <td class="col-date">2025-12-23</td></tr>
    """
    row, = tuple(guideline_rows(template.format(category="고시") + template.format(category="심사지침")))
    assert row["id"] == "20260101-5-0003"
    assert "sno=5&mtgMtrRegSno=0003" in row["url"]


def test_pdf_merged_target_preserves_anchor():
    spans = [
        [(0, 0, 10, 10), (10, 0, 30, 10), (30, 0, 50, 10)],
        [(0, 10, 10, 20), (10, 10, 30, 20), (30, 10, 50, 30)],
        [(0, 20, 10, 30), (10, 20, 30, 30), None],
    ]
    table = SimpleNamespace(rows=[SimpleNamespace(cells=row) for row in spans])
    fields, locators = pdf_fields(
        table, [["연번", "항암요법", "투여대상"], ["1", "A", "대상"], ["2", "B", None]], 2
    )
    assert fields == ["2", "B", "대상"]
    assert locators[2] == {"col": 2, "anchor_row": 1, "anchor_col": 2, "bbox": [30, 10, 50, 30]}


def cell(row, col, text, **kwargs):
    return {"row": row, "col": col, "text": text, **kwargs}


def table(index, matrix, **kwargs):
    return {
        "index": index, "section": 0, "paragraph": index,
        "rows": len(matrix), "cols": len(matrix[0]),
        "cells": [cell(row, col, value) if isinstance(value, str) else value
                  for row, values in enumerate(matrix) for col, value in enumerate(values)
                  if value is not None],
        **kwargs,
    }


def test_rhwp_nested_footnotes_and_merged_cells():
    grid = hwp_grid(table(0, [[cell(0, 0, "병합", rowSpan=2), "A"], [None, "B"]]))
    assert grid[0][0] is grid[1][0]
    nested = table(0, [["연번", "항암요법", "투여대상", "투여단계"],
                       ["24", "표본주7", "대상", "3차"]])
    note = table(1, [["상세 조건"]], containerPath=[{"cell": 3, "paragraph": 3}])
    notice = table(2, [["구분", "세부인정기준 및 방법"], ["99. 비호지킨림프종", cell(
        1, 1, "[투여대상･투여단계･투여요법이 명시된 항암요법]\n주7. 다음과 같음", nested=[nested, note]
    )]])
    proposals, errors = structured_changes([table(0, [["신 설"]]), notice], "sample.hwp")
    assert [e["locator"]["child"] for e in errors] == [1]
    proposal, = proposals
    assert proposal["family"] == "비호지킨림프종"
    assert proposal["notes"][0]["text"] == "주7. 다음과 같음\n상세 조건"
    assert proposal["notes"][0]["locator"]["nested"]["child"] == 1
    baseline = {**proposal, "serial": "2", "tumor": "28", "path": [
        *CHAPTER, "28. 비호지킨림프종", "[투여대상･투여단계･투여요법이 명시된 항암요법]"
    ]}
    assert apply_change(proposal, {"other": baseline})["path"] == baseline["path"]
    assert apply_change({**proposal, "family": "다른 암종"}, {"other": baseline}) is None
    assert apply_change({**proposal, "notes": []}, {"other": baseline}) is None
    assert amendment_target({**proposal, "serial": "2"}, {"other": baseline}) is None


def test_guideline_reads_explicit_effective_date_and_parent_link():
    row = {
        "id": "20261201-2-0001", "portal_date": "20261201", "title": "심사지침",
        "category": "심사지침", "posted": "20261127", "reference": "공고 제2026-269호",
        "url": "https://www.hira.or.kr/item.do", "html": "guideline/item.html",
    }
    raw = """
        <div class="view"><p>■ 심사지침 신설 전체내용</p><div>본문（원문）<br>다음 문장</div>
        <p>■ 신설 공고번호(시행일자)<br>공고 제2026-269호(2026.12.2.)</p>
        <p>보건복지부 고시 제2025-73호 <a href="https://www.law.go.kr/행정규칙">관련 기준</a>
        <a href="https://www.law.go.kr/test?serviceKey=">인증 주소</a></p><script>무시</script></div>
    """.encode()
    result = parse_item(row, raw)
    assert result["valid_from"] == "20261202"
    assert result["action"] == "신설"
    assert "본문(원문)\n다음 문장" in result["text"]
    assert "무시" not in result["text"]
    assert result["source"]["attachment_sha256"] == sha256(raw)
    assert result["parent_criteria"]["urls"] == ["https://www.law.go.kr/행정규칙"]


def test_same_day_notice_order_and_deletion_ranges():
    def item(date, number, issued, action, text):
        src = {"url": "https://www.hira.or.kr/item.do", "notice_no": number, "issued": issued}
        return record("hira_onc", "1", date, "제목", ["절"], text, src, action)

    original = item("20260101", "2025-1", "20251230", "baseline", "본문")
    changed = item("20260301", "2026-9", "20260228", "변경", "개정")
    deleted = item("20260301", "2026-10", "20260228", "삭제", "삭제 전")
    earlier = item("20260301", "2026-50", "20260227", "변경", "먼저 적용")
    earlier["source"].update(issued=None, posted="20260227", date_basis="posted")
    failures = []
    first, last = timeline([deleted, earlier, changed, original], failures)
    assert [row["superseded"]["revision_id"] for row in failures] == [
        earlier["revision_id"], changed["revision_id"]
    ]
    assert first["valid_to"] == last["valid_from"] == "20260301"
    assert last["supersedes"] == first["revision_id"]
    assert last["status"] == "deleted"
    assert last["text"] == ""
    assert "end_unknown" not in last["source"]
    assert last["revision_id"] == sha256(b"1|20260301|")[:16]


def test_guideline_prefers_own_notice_over_replacement_banner():
    from drug_criteria.parsing.hira_guideline import effective_date

    body = """
        ■ 해당 심사지침은 공고 제2020-340호(2021.1.1.시행)으로 변경되었습니다.
        ◈ 공고 제2019-422호(‘20.1.1. 진료분부터)
        ■ 변경 전 심사지침
        ◈ 공고 제2018-1호(2018.1.1. 시행)
    """
    assert effective_date(body, "공고 제2019-422호(행위)")[0] == "20200101"
    assert effective_date("○ 시행일: ’26.11.1.", "공고 제2026-235호")[0] == "20261101"
    assert effective_date("게시일: 2026.12.1.", "") == (None, None)
    assert effective_date("(변경전, 심사지침 시행일 2011.1.24.)\n(2011.3.1. 진료분부터 적용)",
                          "공고 제2019-429호") == (None, None)


def test_guideline_replay_uses_earliest_hira_id_for_explicit_successor():
    from drug_criteria.l1.hira_guideline import link_revisions

    common = {"publisher": "건강보험심사평가원", "url": "https://www.hira.or.kr/item.do"}
    first = record("hira_guideline", "id-first", "20200101", "제목", ["심사지침"], "개정 전",
                   {**common, "issued": "20191227", "notice_no": "2019-422"})
    followup = record("hira_guideline", "id-second", "20210101", "제목", ["심사지침"], "개정 후",
                      {**common, "issued": "20201223", "notice_no": "2020-340"})
    first["replacement"] = {"notice_no": "2020-340", "effective": "20210101", "deleted": False}
    failures = []
    original, updated = timeline(link_revisions([followup, first], failures), failures)
    assert failures == []
    assert updated["item_id"] == "id-first"
    assert updated["action"] == "변경"
    assert updated["valid_to"] is None and "end_unknown" not in updated["source"]
    assert updated["supersedes"] == original["revision_id"]
    assert original["valid_to"] == "20210101"


def test_45663_changes_both_row_18_targets_and_removes_marked_notes():
    from drug_criteria.l1.hira_onc import render_record

    source = {"url": "https://www.hira.or.kr/item.do", "notice_no": "2026-266"}
    for tumor, removed, retained, added in [("28", "6", "7", "8"), ("35", "10", "11", None)]:
        headers = ["연번", "항암요법", "투여대상", "투여단계"]
        if tumor == "35":
            headers += ["투여요법"]
        scope = ["[투여대상이 명시된 항암요법]"]
        path = [*CHAPTER, f"{tumor}. 암종", *scope]
        regimen = f"tisagenlecleucel주{removed}<삭제>, 주{retained}"
        target = "환자"
        if added:
            target += f"주{added}<추가>"
        target += "\n※ 이전 CAR-T 치료를 받지 않은 경우<추가>"
        fields = ["18", regimen, target, "3차 이상"] + (["-"] if tumor == "35" else [])
        baseline = {"tumor": tumor, "serial": "18", "path": path, "headers": headers,
                    "regimen": f"tisagenlecleucel주{removed}, 주{retained}"}
        content = f"{scope[0]}\n주{removed}. 이전 조건<삭제>\n주{retained}. 전처치"
        if added:
            content += f"\n주{added}. 새 기준"
        change_table = table(1, [["구분", "세부인정기준 및 방법"],
                                 [f"{tumor}. 암종", cell(
                                     1, 1, content, nested=[table(0, [headers, fields])]
                                 )]])
        proposals, failures = structured_changes([table(0, [["변 경"]]), change_table], "fixture.hwpx")
        assert failures == []
        proposal, = proposals
        patched = apply_change(proposal, {"row": baseline})
        revision = render_record(patched, source, "20261201", patched["action"])
        assert (revision["action"], revision["valid_from"]) == ("변경", "20261201")
        assert revision["table_fields"]["항암요법"] == f"tisagenlecleucel주{retained}"
        assert revision["table_fields"]["투여대상"] == target.replace("<추가>", "")
        assert {n["label"] for n in revision["footnotes"]} == ({retained, added} if added else {retained})
        assert "이전 조건" not in revision["text"]


def test_45654_replaces_only_institution_clause_on_scoped_notes():
    notice = table(1, [["구분", "세부인정기준 및 방법"], [
        "면역관문억제제 급여인정기관 관련 ‘주’사항\n(1.소세포폐암, 2.비소세포폐암)",
        "▪ 급여인정기관 <변경>\n새 기관 조건\n▪ 급여인정기간: 기간",
    ]])
    proposals, failures = structured_changes([table(0, [["변 경"]]), notice], "fixture.hwpx")
    assert failures == []
    change, = proposals
    note = {"label": "1", "text": "주1. 면역관문억제제(표본)\n▪ 급여인정기관: 옛 조건\n"
                                  "① 종전 기관\n▪ 급여인정기간: 원래 기간", "locator": {"page": 50}}
    current = {key: {"path": [*CHAPTER, heading], "headers": [], "fields": [], "notes": [note], "locator": {}}
               for key, heading in [("a", "10. 소세포폐암"), ("b", "20. 비소세포폐암"),
                                    ("outside", "1. 유방암")]}
    applied, pending = apply_institution_change(change, current)
    assert set(applied) == {"a", "b"}
    assert pending == []
    assert applied["a"]["action"] == "변경"
    assert applied["a"]["notes"][0]["text"] == (
        "주1. 면역관문억제제(표본)\n▪ 급여인정기관:\n새 기관 조건\n▪ 급여인정기간: 원래 기간"
    )
    assert "옛 조건" in current["a"]["notes"][0]["text"]


def test_guideline_keeps_unknown_start_and_explicit_retirement():
    from drug_criteria.l1.hira_guideline import link_revisions

    row = {"id": "historic", "reference": "", "title": "항목", "posted": "20010108",
           "url": "https://www.hira.or.kr/item.do", "html": "item.html", "category": "심사지침"}
    item = parse_item(row, ("<div class='view'>해당 심사지침은 2018.1.18. 자로 삭제되었습니다"
                            "<br>이전 기준의 본문</div>").encode())
    failures = []
    historical, deletion = timeline(link_revisions([item], failures), failures)
    assert failures == []
    assert historical["valid_from"] is None and historical["source"]["start_unknown"]
    assert historical["source"]["notice_no_unknown"]
    assert historical["source"]["issued"] is None and historical["source"]["date_basis"] == "posted"
    assert historical["valid_to"] == deletion["valid_from"] == "20180118"
    assert historical["text"] == "이전 기준의 본문"
    assert deletion["status"] == "deleted" and deletion["text"] == ""


def test_persisted_nested_urls_are_checked_before_writing(tmp_path):
    path = tmp_path / "output.jsonl"
    write_jsonl(path, [{"source": {"provenance": ["https://www.hira.or.kr/?x=1&amp;%73erviceKey=secret"]},
                        "reason": "시험용 https://www.hira.or.kr/?OC=secret",
                        "url": "https://www.hira.or.kr/item.do?x=1"}], compact=True)
    output = path.read_text()
    assert "secret" not in output
    assert "https://www.hira.or.kr/item.do?x=1" in output


def test_cached_pdf_layout_for_handbook_and_45663():
    from drug_criteria.parsing.hira_onc_pdf import pdf_tables

    amendment = HIRA_RAW / "onc/attachments/45663-6.bin"
    if not amendment.exists() or not (HIRA_RAW / COMPILATION).exists():
        pytest.skip("HIRA 원본 PDF 캐시 없음")
    pdfplumber = pytest.importorskip("pdfplumber")

    with pdfplumber.open(HIRA_RAW / COMPILATION) as doc:
        for page, number, expected, merged in [
            (50, 0, 1, ["LD"]),
            (50, 1, 3, ["LD, ED", "LD, ED", "ED"]),
            (52, 0, 5, ["stage Ⅲ"] * 4),
        ]:
            grid = pdf_tables(doc.pages[page - 1])[number]
            matrix = grid.extract()
            assert len(matrix) - 1 == expected
            assert [pdf_fields(grid, matrix, row)[0][2] for row in range(1, len(merged) + 1)] == merged

    with pdfplumber.open(amendment) as doc:
        pages = [[compact(c or "") for row in pdf_tables(doc.pages[i - 1])[0].extract() for c in row]
                 for i in (4, 5, 6, 7)]
    assert pages[0].count("연번18") == 2
    assert "투여단계3차이상" in pages[0] and "투여단계2차또는3차이상" in pages[0]
    assert "투여요법-" in pages[0]
    assert any("<삭제>주11." in cell for cell in pages[1])
    assert any("주6<삭제>" in cell and "불응성주8<추가>" in cell for cell in pages[2])
    assert any("주8." in cell and "최소3주기이상" in cell for cell in pages[3])
    assert any("주10<삭제>" in cell and "car-t세포치료를받지않은경우" in cell for cell in pages[3])


@pytest.mark.parametrize("url", [
    "/detail?x=1&amp;%73erviceKey=opaque",
    "?data_go_key=opaque",
    "https://www.hira.or.kr/item?%44ATA_GO_KEY=opaque",
    "//www.hira.or.kr/item?%6fC=opaque",
])
def test_credential_guard_at_all_persistence_boundaries(tmp_path, monkeypatch, url):
    from drug_criteria.infra.common import has_credential_query, validate_credential_urls
    from drug_criteria.infra.common import validate_credential_fields
    from drug_criteria.sources.hira.cache import Cache

    assert has_credential_query(url)
    with pytest.raises(ValueError, match="인증정보"):
        validate_credential_urls(url)
    value = {"locator": {"url": url}, "error": f"응답 주소 {url}"}
    with pytest.raises(ValueError, match="인증정보"):
        validate_credential_fields(value)
    output = tmp_path / "record.jsonl"
    write_jsonl(output, [value], compact=True)
    assert "opaque" not in output.read_text()
    page = f'<a href="{url}">첨부</a>'.encode()
    monkeypatch.setattr("drug_criteria.sources.hira.cache.http_get", lambda *_args, **_kwargs: page)
    for name in ("detail.html", "detail.txt", "attachment.bin"):
        with pytest.raises(ValueError, match="인증정보"):
            Cache(tmp_path).get("https://www.hira.or.kr/item", name)
        assert not (tmp_path / name).exists()


def test_cache_persists_public_relative_link(tmp_path, monkeypatch):
    from drug_criteria.sources.hira.cache import Cache

    page = b'<a href="/detail?pgmid=HI&amp;notice=42">Source</a>'
    monkeypatch.setattr("drug_criteria.sources.hira.cache.http_get", lambda *_args, **_kwargs: page)
    assert Cache(tmp_path).get("https://www.hira.or.kr/item", "detail.html") == page
    assert (tmp_path / "detail.html").read_bytes() == page


def test_cache_checks_multiline_html_links(tmp_path, monkeypatch):
    from drug_criteria.sources.hira.cache import Cache

    page = b'<a href="/detail?x=1&amp;%73ervice\nKey=opaque">Download</a>'
    monkeypatch.setattr("drug_criteria.sources.hira.cache.http_get", lambda *_args, **_kwargs: page)
    with pytest.raises(ValueError, match="인증정보"):
        Cache(tmp_path).get("https://www.hira.or.kr/item", "detail.html")
    assert not (tmp_path / "detail.html").exists()


def test_warning_keeps_original_revision_and_its_provenance():
    from drug_criteria.l1.hira_onc_reconciliation import warn

    original_source = {"url": "https://www.hira.or.kr/baseline", "notice_no": "2025-210",
                       "issued": "20250925", "attachment_sha256": "baseline", "locator": {"page": 50}}
    item = record("hira_onc", "a", "20251001", "A", CHAPTER, "본문", original_source)
    event = {"kind": "unapplied_amendment", "effective": "20260601", "source": {
        "url": "https://www.hira.or.kr/notice", "notice_no": "2026-1",
        "issued": "20260529", "attachment_sha256": "amendment", "locator": {"table": 4, "row": 2},
    }}
    warn(item, event)
    current, = timeline([item], [])
    assert (current["valid_from"], current["valid_to"], current["action"], current["text"]) == (
        "20251001", None, "baseline", "본문"
    )
    assert current["source"] == {**original_source, "end_unknown": True, "unverified_from": "20260601"}
    assert current["validity_warnings"] == [event]


def test_cached_45656_and_45658_replay(tmp_path, monkeypatch):
    import json
    import os
    import shutil

    from drug_criteria.l1 import hira_onc as onc

    if not (HIRA_RAW / "onc/attachments/45656-1.bin").exists() or not (
        HIRA_RAW / "onc/attachments/45658-1.bin"
    ).exists():
        pytest.skip("HIRA 개정 원본 캐시 없음")
    if not L1_ITEMS.joinpath("hira_onc.jsonl").exists():
        pytest.skip("HIRA 편람 기준본 없음")
    if not shutil.which("rhwp") and not os.environ.get("RHWP_BIN"):
        pytest.skip("rhwp 실행 파일 없음")
    pytest.importorskip("pdfplumber")

    def rows(path):
        return [json.loads(line) for line in path.read_text().splitlines()]

    original = {row["item_id"]: row for row in rows(L1_ITEMS / "hira_onc.jsonl")
                if row["action"] == "baseline" and row["item_id"].startswith(
                    ("Ⅰ/1/", "Ⅰ/31/", "Ⅰ/39/", "Ⅰ/40/")
                )}
    drafts = []
    for key, item in original.items():
        headers = list(item["table_fields"])
        drafts.append({"tumor": key.split("/")[1], "path": item["path"], "serial": key.rsplit("/", 1)[1],
                       "headers": headers, "fields": list(item["table_fields"].values()),
                       "regimen": item["table_fields"][headers[header_columns(headers)]],
                       "notes": item["footnotes"], "locator": item["source"]["locator"]})
    baseline_source = original["Ⅰ/40/34"]["source"].copy()
    for key in ("end_unknown", "unverified_from", "partial", "unresolved"):
        baseline_source.pop(key, None)
    monkeypatch.setattr(onc, "pdf_baseline", lambda _path: (drafts, [], baseline_source, "20251001"))
    read_json = onc.read_json

    def scoped_manifest(path):
        value = read_json(path)
        if path.name == "listings.json":
            return {"onc": [row for row in value["onc"] if row["id"] in {"45656", "45658"}]}
        return value

    monkeypatch.setattr(onc, "read_json", scoped_manifest)
    onc.run(HIRA_RAW, tmp_path)
    replayed = rows(tmp_path / "hira_onc.jsonl")
    six, eight = rows(tmp_path / "hira_onc.reconciliation.jsonl")
    patched = {
        f"Ⅰ/31/대상·단계 명시/{section}/{serial}"
        for section, serials in [("1.새로이진단된다발골수종", [2, 5, 8]), ("2.이전치료에실패한경우", [4, 9, 12])]
        for serial in serials
    } | {"Ⅰ/40/45"}
    assert six["expected"]["변경"]["regimens"] == six["applied_regimens"]["변경"] == 6
    assert set(six["applied_ids"]["변경"]) == patched
    assert six["affected_unresolved_ids"] == []
    for item in replayed:
        if item["item_id"] not in patched or item["valid_from"] != "20260601":
            continue
        assert item["action"] == "변경" and item["source"]["notice_no"] == "2026-136"
        if item["item_id"] == "Ⅰ/40/45":
            assert item["table_fields"]["비고"] == "공고 범위 제외"
            assert "(비급여)" not in item["table_fields"]["허가사항"]
        else:
            assert "daratumumab(IV)" in item["text"]
    closed = {row["item_id"] for row in replayed if row["valid_to"] == "20260601"}
    assert closed == patched
    assert eight["expected"]["신설"]["regimens"] == eight["applied_regimens"]["신설"] == 9
    assert eight["affected_unresolved_ids"] == []
    assert [entry["family"] for entry in eight["unresolved_notice_scope"]] == ["g-csf주사제"]
    added_id, = eight["applied_ids"]["신설"]
    new, = [row for row in replayed if row["item_id"] == added_id]
    assert (new["action"], new["valid_from"], new["table_fields"]["주요암종"]) == ("신설", "20260701", "유방암")
    assert len(new["source"]["locator"]["continuations"]) == 8
    assert all(row["valid_to"] != "20260701" for row in replayed if row["item_id"] in original)


@pytest.fixture(scope="module")
def r4_oncology(tmp_path_factory):
    import json
    import os
    import shutil

    from drug_criteria.l1 import hira_onc as onc

    artifacts = [HIRA_RAW / "onc/attachments" / filename for filename in (
        "45649-1.bin", "45649-2.bin", "45649-4.bin",
        "45650-3.bin", "45652-1.bin", "45652-2.bin", "45652-4.bin",
        "45654-1.bin", "45654-2.bin", "45659-1.bin", "45659-4.bin",
        "45660-2.bin", "45661-2.bin", "45661-6.bin", "45662-3.bin", "45662-5.bin", "45662-6.bin",
    )]
    if not all(path.exists() for path in artifacts) or not (HIRA_RAW / "listings.json").exists():
        pytest.skip("R4 HIRA 개정 원본 캐시 없음")
    if not shutil.which("rhwp") and not os.environ.get("RHWP_BIN"):
        pytest.skip("rhwp 실행 파일 없음")
    pytest.importorskip("pdfplumber")

    def rows(path):
        return [json.loads(line) for line in path.read_text().splitlines()]


    drafts, _, baseline_source, baseline_date = onc.pdf_baseline(HIRA_RAW / onc.COMPILATION)
    listings = onc.read_json(HIRA_RAW / "listings.json")
    read_json = onc.read_json
    output = tmp_path_factory.mktemp("r4-onc")
    missing = tmp_path_factory.mktemp("r4-onc-unapplied")
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(onc, "pdf_baseline", lambda _path: (drafts, [], baseline_source, baseline_date))
        patch.setattr(onc, "read_json", lambda path: listings if path.name == "listings.json" else read_json(path))
        onc.run(HIRA_RAW, output)
        listings["onc"] = [row for row in listings["onc"] if row["id"] in {"45652", "45662"}]
        incomplete = [row for row in drafts
                      if row_key(row["tumor"], row["path"], row["serial"]) not in {
                          "Ⅰ/40/28", "Ⅰ/7-2/2.고식적요법(palliative)/가.투여단계:1차이상/1",
                      }]
        patch.setattr(onc, "pdf_baseline", lambda _path: (incomplete, [], baseline_source, baseline_date))
        onc.run(HIRA_RAW, missing)
    return (rows(output / "hira_onc.jsonl"),
            {row["id"]: row for row in rows(output / "hira_onc.reconciliation.jsonl")},
            {row["id"]: row for row in rows(missing / "hira_onc.reconciliation.jsonl")})


@pytest.mark.parametrize("key,prior_id,date,notice,action", [
    ("Ⅰ/21/4", "cfbc181573e2940c", "20251201", "2025-256", "삭제"),
    ("Ⅰ/21/1", "70a795bbd231c179", "20251201", "2025-256", "변경"),
    ("Ⅰ/40/28", "36b6eb5bf62287a9", "20261101", "2026-232", "삭제"),
    ("Ⅰ/40/43", "fbf820a635bf8f30", "20261101", "2026-232", "변경"),
])
def test_r4_source_confirmed_oncology_revisions(r4_oncology, key, prior_id, date, notice, action):
    rows, _, _ = r4_oncology
    previous, changed = [row for row in rows if row["item_id"] == key]
    assert (previous["revision_id"], previous["valid_to"], previous["verified_current"]) == (prior_id, date, False)
    assert (changed["supersedes"], changed["valid_from"], changed["action"]) == (prior_id, date, action)
    source = changed["source"]
    assert source["notice_no"] == notice
    assert source["attachment_sha256"] == sha256((HIRA_RAW / source["locator"]["artifact"]).read_bytes())
    if action == "삭제":
        assert changed["status"] == "deleted" and changed["text"] == "" and not changed["verified_current"]
        assert any("<삭제>" in field for field in changed["withdrawn_fields"].values())
    elif key == "Ⅰ/21/1":
        assert changed["table_fields"]["연번"] == "2"
        assert changed["table_fields"]["투여단계"] == "1차 이상"
        assert changed["table_fields"]["투여대상"] == "악성흑색종"
        assert "고식적요법" in changed["text"]
    else:
        assert "ivosidenib(비급여)" in compact(previous["table_fields"]["허가사항"])
        assert "비급여" not in changed["text"] and "IDH1" in changed["table_fields"]["허가사항"]
        assert source["locator"]["printed_serial"] == "56\n<변경>"


def test_r4_scope_and_action_inventory_reconcile_separately(r4_oncology):
    rows, reconciliations, incomplete_replay = r4_oncology
    incomplete = incomplete_replay["45662"]
    melanoma, late = (reconciliations[key] for key in ("45649", "45662"))
    unrelated, = [row for row in rows if row["revision_id"] == "08d98eb30896415d"]
    assert unrelated["verified_current"] and "unresolved_scope_refs" not in unrelated
    expected = melanoma["expected"]
    assert [expected[action]["regimens"] for action in ("신설", "변경", "삭제")] == [9, 81, 9]
    assert [expected[action]["locators"]["regimens"]["page"] for action in ("신설", "변경", "삭제")] == [2, 3, 3]
    assert melanoma["structured"]["변경"] == 88
    assert melanoma["published_minus_applied"] == {"신설": 0, "변경": 0, "삭제": 0}
    assert late["expected"]["삭제"]["regimens"] == 1
    assert late["expected"]["삭제"]["locators"]["regimens"]["page"] == 2
    assert late["published_minus_applied"]["삭제"] == 0 and late["published_unapplied"] == []
    assert incomplete["published_minus_applied"]["삭제"] == 1
    unapplied, = incomplete["published_unapplied"]
    assert (unapplied["action"], unapplied["count"], unapplied["unit"], unapplied["effective"]) == (
        "삭제", 1, "regimens", "20261101")
    assert unapplied["locator"] == late["expected"]["삭제"]["locators"]["regimens"]
    scopes = {scope["scope_id"]: scope for notice in reconciliations.values()
              for scope in notice["unresolved_notice_scope"]}
    intersecting = [row for row in rows if row.get("unresolved_scope_refs")]
    assert intersecting
    for row in intersecting:
        for ref in row["unresolved_scope_refs"]:
            scope = scopes[ref["scope_id"]]
            assert ref["effective"] == scope["effective"] == reconciliations[ref["scope_id"].split("/")[0]]["valid_from"]
            assert row["item_id"] in scope["intersecting_ids"]
        assert not row["verified_current"]


@pytest.mark.parametrize("key,prior_notice", [
    ("Ⅰ/21/대상·단계 명시/4", "2025-256"),
    ("Ⅰ/7-2/2.고식적요법(palliative)/가.투여단계:1차(first-line)/1", "2026-50"),
])
def test_r6_45654_replaces_old_institution_box(r4_oncology, key, prior_notice):
    rows, notices, _ = r4_oncology
    revisions = {row["revision_id"]: row for row in rows}
    changed, = [row for row in rows if row["item_id"] == key and row["valid_from"] == "20260402"]
    prior = revisions[changed["supersedes"]]
    assert prior["source"]["notice_no"] == prior_notice
    old, = prior["footnotes"]
    new, = changed["footnotes"]
    clause = INSTITUTION_CLAUSE.search(old["text"])
    assert "지역응급센터" in clause[0] and "〈다음〉" in compact(clause[0])
    assert "상급종합병원" in new["text"] and "지역응급센터" not in changed["text"]
    assert "〈다음〉" not in compact(new["text"])
    assert new["text"].endswith(old["text"][clause.end():])
    assert "급여인정기간" in new["text"] and "사후관리" in new["text"] and "모니터링" in new["text"]
    assert prior["table_fields"] == changed["table_fields"]
    assert notices["45654"]["applied_regimens"]["변경"] == 43
    assert all("지역응급센터" not in row["text"] for row in rows if row["valid_from"] == "20260402")


def test_r6_45662_printed_serial_cannot_revive_45661_deleted_regimen(r4_oncology):
    rows, _, _ = r4_oncology
    tombstone, = [row for row in rows if row["revision_id"] == "cad6f582c72b37e3"]
    addition, = [row for row in rows if row["valid_from"] == "20261101" and row["action"] == "신설"
                 and row["table_fields"]["연번"] == "11" and row["item_id"].startswith("Ⅰ/40/")]
    assert tombstone["item_id"] == "Ⅰ/40/11"
    assert tombstone["valid_from"] == "20261001" and tombstone["valid_to"] is None
    assert tombstone["status"] == "deleted" and "zolbetuximab" in tombstone["title"]
    assert addition["item_id"].startswith("Ⅰ/40/11-") and "nivolumab" in addition["title"]
    assert addition["supersedes"] is None


def test_r6_45659_off_label_chapter_dependency_and_row_scope(r4_oncology):
    rows, notices, _ = r4_oncology
    relevant, = [row for row in rows if row["revision_id"] == "4ab96617938508d1"]
    unrelated, = [row for row in rows if row["revision_id"] == "08d98eb30896415d"]
    notice = notices["45659"]
    dependency, = notice["chapter_dependencies"]
    assert dependency["effective"] == "20260801" and dependency["effective_to"] is None

    def dependencies_for(row, use, date):
        return [rule for rule in notice["chapter_dependencies"] if rule["chapter"] == row["path"][0]
                and rule["effective"] <= date and rule["applies_when"]["use"] == use]

    assert dependencies_for(relevant, "off_label", "20260801") == [dependency]
    assert dependencies_for(relevant, "off_label", "20260731") == []
    assert dependencies_for(unrelated, "on_label", "20260901") == []
    assert dependency["scope_ids"] == [f"45659/{i}" for i in range(1, 6)]
    assert "사전 신청 절차" in notice["unresolved_notice_scope"][0]["source_text"]
    assert all(not scope["intersecting_ids"] for scope in notice["unresolved_notice_scope"])
    assert relevant["unresolved_scope_refs"] == [{"scope_id": "45660/1", "effective": "20260901"}]
    assert unrelated["verified_current"] and "unresolved_scope_refs" not in unrelated
    assert not notices["45658"]["unresolved_notice_scope"][0]["intersecting_ids"]
    deficit, = notice["published_unapplied"]
    assert (deficit["action"], deficit["unit"], deficit["count"]) == ("변경", "items", 1)
    assert deficit["scope_ids"] == dependency["scope_ids"]


def test_r6_45652_withdraws_note_without_deleting_regimen(r4_oncology):
    rows, notices, incomplete = r4_oncology
    prior, = [row for row in rows if row["revision_id"] == "09521877a9665465"]
    changed, = [row for row in rows if row["supersedes"] == prior["revision_id"]]
    assert prior["valid_to"] == changed["valid_from"] == "20260301"
    assert changed["status"] == "in_force" and changed["action"] == "변경"
    assert changed["table_fields"]["투여대상"] == prior["table_fields"]["투여대상"]
    assert changed["footnotes"] == [] and "주1" not in changed["text"] and "durvalumab" not in changed["text"]
    withdrawal, = notices["45652"]["applied_note_withdrawals"]
    assert withdrawal["published_action"] == "삭제" and withdrawal["revision_id"] == changed["revision_id"]
    assert withdrawal["notes"][0]["locator"]["table"] == 6
    assert notices["45652"]["expected"]["삭제"]["regimens"] is None
    assert all(item["action"] != "삭제" for item in notices["45652"]["published_unapplied"])
    assert {(item["unit"], item["count"]) for item in incomplete["45652"]["published_unapplied"]
            if item["action"] == "삭제"} == {("notes", 1), ("items", 1)}


def test_r6_structural_entries_are_retained_outside_unresolved_scopes(r4_oncology):
    _, notices, _ = r4_oncology
    assert [edit["kind"] for edit in notices["45649"]["structural_edits"]] == ["structural_edit"] * 3
    marker, = notices["45650"]["structural_edits"]
    assert marker["kind"] == "omission_marker" and all(field == "(중략)" for field in marker["fields"])
    assert not notices["45649"]["unresolved_notice_scope"] and not notices["45650"]["unresolved_notice_scope"]
