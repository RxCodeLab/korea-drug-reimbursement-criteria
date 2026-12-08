import json
import re
import subprocess
from copy import deepcopy
from dataclasses import replace
from datetime import datetime, timezone
from hashlib import sha256
from html import escape
from pathlib import Path
from xml.etree import ElementTree

import pytest

from drug_criteria.cli import build_site as publication_cli
from drug_criteria.contracts.coverage_dates import member_state, parse_date, revision_fragment, serialize_date, today_kst
from drug_criteria.contracts.coverage_display import benefit_path, title_display
from drug_criteria.contracts.publication import PublicationRecords
from drug_criteria.site import build as site_build
from drug_criteria.site.build import approved_output, build_output
from drug_criteria.site.changes import atom_feed, change_page
from drug_criteria.site.coverage import coverage_page
from drug_criteria.site.criterion import criteria_page
from drug_criteria.site.home import render_index_page
from drug_criteria.site.inputs import SiteInputs
from drug_criteria.site.urls import page_slugs
from drug_criteria.verify.book_text import BookText, record_texts, source_texts
from drug_criteria.verify.coverage import (
    BENEFIT_SUCCESSIONS, BOOKS, DRUG_REFERENCE_GAPS, LOOKUP_GZIP_LIMIT, assemble_coverage, check_lookup_size,
    drug_date_members, load_registry, validate_staged,
)
from drug_criteria.verify.series import load_series, series_document
from tests.site_test_support import normalized_document, search_db_document


def test_care_dates_use_korean_midnight_and_strict_calendar():
    assert today_kst(datetime(2026, 12, 5, 14, 59, tzinfo=timezone.utc)) == "20261205"
    assert today_kst(datetime(2026, 12, 5, 15, 0, tzinfo=timezone.utc)) == "20261206"
    assert serialize_date(parse_date("00040229")) == "00040229"
    for invalid in ("20260229", "20261301", "2026-12-06", "00000001", "２０２６１２０６", "20261206\n"):
        with pytest.raises(ValueError):
            parse_date(invalid)


def test_atom_limits_effective_dates_and_entry_count_without_trimming_html():
    def change(day, number):
        return (day, "약제", f"기준 {number}", "변경", "https://www.law.go.kr/", "2024-1",
                f"criteria/{number}.html#revision-1")

    def dates(changes):
        feed = ElementTree.fromstring(atom_feed(changes, "20240229"))
        return [entry.text[:10] for entry in feed.findall("a:entry/a:updated", {"a": "http://www.w3.org/2005/Atom"})]

    boundary = [change("20240301", 1), change("20240229", 2), change("20230228", 3), change("20230227", 4)]
    assert dates(boundary) == ["2024-02-29", "2023-02-28"]
    history = [change("20240229", number) for number in range(5, 305)] + boundary[2:]
    assert dates(history) == ["2024-02-29"] * 300
    assert change_page(history).count(b"<time ") == 302


def test_publication_binds_drug_revision_to_the_corrected_attachment(tmp_path, monkeypatch, site_class_names):
    document = search_db_document()
    document["complete"] = True
    document["attachments"].append({
        **document["attachments"][0], "ordinal": 3, "original_name": "별지 수정.hwpx", "sha256": "d" * 64,
    })
    document["entries"].append({
        **document["entries"][0], "attachment_ordinal": 3, "attachment_sha256": "d" * 64, "body": "수정 기준",
    })
    version = document["version"]
    normalized = tmp_path / "normalized"
    normalized.mkdir()
    (normalized / f'{version["행정규칙일련번호"]}.json').write_text(json.dumps(document))
    (tmp_path / "versions.json").write_text(json.dumps([version]))
    (tmp_path / "collection.json").write_text('{"last_success_date":"20260409"}')
    monkeypatch.setattr(publication_cli, "prepare_publication",
                        lambda *args, **kwargs: PublicationRecords([document], []))
    public = tmp_path / "public"
    publication_cli.publish(tmp_path, public, phase1=True)
    view = json.loads((public / "coverage/phase1.json").read_bytes())
    revision, = view["date_members"]
    assert revision["attachment_ordinal"] == 3
    assert member_state(revision, "20100101") == "해당일 확인 불가"
    assert member_state(revision, "20260401") == "시행 중"
    rows = json.loads((public / "search-index.json").read_bytes())
    assert {row["coverage_ordinal"] for row in rows} == {1, 3}
    assert (public / "changes/index.html").read_text().count("<time ") == 1
    controls = {path.relative_to(public).as_posix(): path.read_text(encoding="utf-8") for path in public.rglob("*.html")
                if 'id="care-date-control"' in path.read_text(encoding="utf-8")}
    assert "index.html" in controls and any(path.startswith("criteria/") for path in controls)
    for page in controls.values():
        assert 'id="care-date-control" data-collected="20260409" hidden>' in page
        assert '<p id="care-date-stale" hidden>자료는 2026-04-09까지 확인했습니다. ' in page
        assert '<button id="care-date-today" type="button" hidden>오늘로 보기</button>' in page
        assert "care-date-stale-use" not in page and "기준으로 보기" not in page


def test_reviewed_drug_reference_gap_stops_positive_evidence_at_cutoff():
    claim = next(row for row in json.loads(DRUG_REFERENCE_GAPS.read_bytes()) if "alemtuzumab" in row["locator"])
    row = dict(item_id="[119]alemtuzumab주사제", revision_id="e89b4de0f2706e11", action="변경", status="in_force",
               valid_from="20200601", valid_to=None,
               source={**claim, "notice_no": "2020-107", "baseline_missing": True})
    member, = drug_date_members([row], "20261208")
    assert member_state(member, "20210131") == "시행 중"
    assert member_state(member, "20210201") == "해당일 확인 불가"
    assert member_state(member, "20100101") == "해당일 확인 불가"



def test_generated_revision_toggle_renders_effective_text_and_marks_table_merges():
    record = {"title": "예시", "class_no": "219", "class_header": "", "action": "변경",
              "notice_date": "20260401", "notice_number": "2026-1", "sequence": "01",
              "effective_date": "20260401", "identity": "item", "body": "신규"}
    older = {**record, "sequence": "00", "notice_number": "2025-1", "effective_date": "20250101"}
    html = criteria_page(record, [record, older], "criteria/item.html", coverage_members={})
    assert f'data-diff-previous="{revision_fragment(older)}"' in html
    scripts = [script for script in re.findall(r"<script(?: [^>]*)?>(.*?)</script>", html, re.S)
               if "const RevisionDiff=" in script]
    subprocess.run(["node", "-e", """
const vm = require('node:vm');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const node = tag => ({tag, textContent:'', children:[], append(child){this.children.push(child)}});
const newArticle = {dataset:{title:'새 이름'}}, prior = {dataset:{title:'이전 이름'}};
for(const [article,span] of [[newArticle,2],[prior,1]]){
  article.querySelector = selector => selector==='[data-operative-text]' && article===newArticle
    ? {textContent:'유지된 시행 조건'} : null;
  article.querySelectorAll = selector => selector==='.notice-body'
    ? [{textContent:article===newArticle?'(현행과 같음)':'유지된 시행 조건'}]
    : [{closest:()=>null,rows:[{cells:[{textContent:'검사',rowSpan:span,colSpan:1}]}]}];
}
let toggle;
const panel = {...node('details'), open:true, childElementCount:1, dataset:{diffPrevious:'revision-2'},
  closest:()=>newArticle, addEventListener(type,callback){if(type==='toggle')toggle=callback}};
const document = {querySelectorAll:()=>[panel], createElement:node,
  getElementById:()=>({closest:()=>({matches:()=>true,...prior})})};
vm.runInNewContext(fs.readFileSync(0,'utf8'), {document});
assert.equal(typeof toggle,'function','generated toggle must have a handler');
toggle();
const marked = branch => branch.flatMap(n=>['ins','del'].includes(n.tag)?[n.textContent]:marked(n.children));
assert.deepEqual(marked(panel.children).slice(0,2), ['이전 이름','새 이름']);
assert.ok(marked(panel.children).includes('검사'));
panel.children=[];
newArticle.querySelector = ()=>null;
newArticle.querySelectorAll = selector => selector==='.notice-body' ? [{textContent:'유지된 시행 조건'}]
  : [{closest:()=>null,rows:[{cells:[{textContent:'검사',rowSpan:2,colSpan:1}]}]}];
toggle();
assert.ok(marked(panel.children).includes('검사 (2행 병합)'));
"""], input="\n".join(scripts), text=True, check=True)


def test_benefit_state_requires_positive_evidence_and_excludes_deletion():
    row = dict(kind="operative", valid_from="20260101", valid_to="20260701", unverified_from="20260501",
               proof=[{"checked_through": "20261206"}])
    cases = {
        "20251231": "시행 전", "20260101": "시행 중", "20260430": "시행 중",
        "20260501": "해당일 확인 불가", "20260701": "종료",
    }
    assert {value: member_state(row, value) for value in cases} == cases
    assert member_state({**row, "proof": []}, "20260101") == "해당일 확인 불가"
    assert member_state({**row, "kind": "observation"}, "20260101") == "해당일 확인 불가"
    assert member_state({**row, "kind": "deletion"}, "20260101") == "종료"
    assert member_state({**row, "valid_to": None, "unverified_from": None,
                         "proof": [{"checked_through": "20260101"}]}, "20260102") == "해당일 확인 불가"


def test_drug_deletion_expires_at_reinstatement_and_at_the_evidence_horizon():
    def edition(revision, start, end, action, status):
        return dict(item_id="[259]atosiban주사제", revision_id=revision, valid_from=start, valid_to=end,
                    action=action, status=status, source={"locator": f"{revision}:1:[259]atosiban주사제",
                    "attachment_sha256": "b" * 64, "notice_no": "2025-102" if end else "2025-169"})

    rows = [edition("1", "20250701", "20251001", "삭제", "deleted"),
            edition("2", "20251001", None, "신설", "in_force")]
    removed, reinstated = drug_date_members(rows, "20261208")
    assert removed["proof"] == [{"checked_through": "20261208"}]
    expected = {"20250630": "해당일 확인 불가", "20250701": "종료", "20250930": "종료",
                "20251001": "해당일 확인 불가", "20261209": "해당일 확인 불가"}
    assert {day: member_state(removed, day) for day in expected} == expected
    assert member_state(reinstated, "20251001") == "시행 중"
    assert member_state(reinstated, "20261209") == "해당일 확인 불가"
    horizon, = drug_date_members([{**rows[0], "valid_to": None}], "20261208")
    assert member_state(horizon, "20261208") == "종료"
    assert member_state(horizon, "20261209") == "해당일 확인 불가"
    assert member_state({**removed, "proof": []}, "20250701") == "해당일 확인 불가"


def test_benefit_deletion_has_checked_evidence(series_inputs):
    _, _, inputs, _ = series_inputs
    deleted = deepcopy(inputs.series_documents[0])
    entry, = deleted["entries"]
    entry.update(action="삭제", status="deleted", valid_to="20260901")
    content, _ = assemble_coverage(PublicationRecords([], []), [deleted], inputs.series_notes,
                                   page_slugs, as_of="20261208", reviewed_conflicts=[], reviewed_successions=[])
    member, = json.loads(content)["benefit_members"]
    assert member["proof"][0]["checked_through"] == "20261130"
    assert member_state(member, "20260831") == "종료"
    assert member_state(member, "20260901") == "해당일 확인 불가"


def test_display_aliases_are_scoped_to_series_and_parent():
    assert title_display("코일\n   색전술\u00a0인정 기준 ") == "코일 색전술 인정 기준"
    for heading in ("I. 행위", "Ⅰ. 행위"):
        assert benefit_path("mohw_benefit", (heading, "제2장 검사료")) == ("행위", ("행위", "제2장 검사료"))
    for heading in ("III. 치료재료", "Ⅲ. 치료재료"):
        assert benefit_path("mohw_benefit", (heading, "4. 처치 및 수술료 등")) == (
            "치료재료", ("치료재료", "제4장 처치 및 수술료 등"))
    assert benefit_path("mohw_benefit", ("Ⅰ. 행위", "4. 처치 및 수술료 등"))[1][-1] == "4. 처치 및 수술료 등"
    assert benefit_path("mohw_benefit", ("Ⅵ. 요양병원",))[0] == "요양병원"
    assert benefit_path("mohw_benefit", ("Ⅶ. 호스피스 제1부 입원형 호스피스",))[0] == "호스피스"
    assert benefit_path("hira_guideline", ("Ⅰ. 행위",))[0] == "미분류"
    assert benefit_path("mohw_benefit", ("확인되지 않은 제목의 행위",))[0] == "미분류"


def test_registry_covers_inventory_and_rejects_unapproved_endpoint(tmp_path):
    sources = load_registry()
    assert len(sources) == len({row["id"] for row in sources}) == 77
    assert {row["phase"] for row in sources} == {"A", "B", "C"}
    material = next(row for row in sources if row["id"] == "hira-material-file")
    assert len([feed for feed in material["feeds"] if feed["role"] == "link"]) == 1
    assert {"36723", "28464"} <= set(material["dependencies"])
    sources[0]["feeds"][0]["official_url"] = "https://www.law.go.kr/LSW/lsInfoP.do?unapproved=sample"
    registry = tmp_path / "registry.json"
    registry.write_text(json.dumps(sources))
    with pytest.raises(ValueError, match="공식 주소"):
        load_registry(registry)


def test_coverage_shows_matching_registry_values_in_the_table_and_static_list():
    publication = PublicationRecords([], [])
    content, _ = assemble_coverage(publication, [], {}, page_slugs, as_of="20261206")
    view = json.loads(content)
    page = coverage_page(view)
    table, cards = page.split('<ul class="coverage-list" role="list">')
    assert table.count('<th scope="row">') == cards.count("<li><h2>") == 77
    assert "<h2>국민건강보험법</h2>" in cards
    for field in ("단계", "게시 방식", "이력 범위", "원장·게시 수"):
        assert cards.count(f"<dt>{field}</dt>") == 77
        assert f'<th scope="col">{field}</th>' in table
    for value in ("66판 (연혁 63) · 2024년 6건, 2025년 2건, 2026년(조사일까지) 3건",
                  "원장 0건<br>게시 0건"):
        assert value in table and value in cards
    assert "A 기본 건강보험 자료 · B 건강보험 추가 자료 · C 의료급여 자료" in table
    assert "출처가 연혁으로 분류한 판 수" in table
    assert "6/2/3" not in page


def test_search_date_hint_precedes_the_separate_labelled_care_date_editor():
    page = render_index_page([], "", coverage={"sources": [], "benefit_members": []}, coverage_bytes=b"{}")
    assert 'aria-describedby="search-scope query-help"' in page
    assert page.index('id="query-help"') < page.index('id="care-date-control"')
    assert 'aria-controls="care-date-editor" aria-expanded="false"' in page
    assert '<div id="care-date-editor" hidden><label for="care-date">진료일</label>' in page
    assert 'aria-describedby="care-date-scope care-date-error"' in page
    assert 'id="care-date-error" role="status"' in page


def test_date_control_carries_the_last_collection_date_on_every_page_kind():
    from drug_criteria.site.annex import annex_pages
    from drug_criteria.site.coverage import date_control
    from drug_criteria.site.targets import target_page
    notice = ('<p id="care-date-stale" hidden>자료는 2026-12-08까지 확인했습니다. '
              '<span id="care-date-unchecked" hidden>오늘 날짜는 아직 확인 전입니다.</span>'
              '<button id="care-date-today" type="button" hidden>오늘로 보기</button></p>')
    for markup in (date_control(collected="20261208"), date_control(search=True, collected="20261208"),
                   date_control(benefit=True, collected="20261208")):
        assert 'id="care-date-control" data-collected="20261208" hidden>' in markup
        assert markup.endswith(notice + "</div>")
    for unsafe in ("", "<u>20261", "2026-12-08", "202612089"):
        markup = date_control(collected=unsafe)
        assert 'data-collected="" hidden>' in markup and "care-date-stale" not in markup
    record = {"title": "예시", "class_no": "219", "class_header": "", "action": "변경", "notice_date": "20260401",
              "notice_number": "2026-1", "sequence": "01", "effective_date": "20260401", "identity": "item", "body": "신규"}
    target = {"label": "pregabalin", "type": "ingredient", "applies": [], "hira": [], "regimens": [], "related": [],
              "candidates": [], "products": [], "permits": [], "parts": [], "ingredient_codes": [], "korean_names": []}
    annex = {"version": {"시행일자": "20260401", "발령일자": "20260401", "발령번호": "2026-1", "행정규칙일련번호": "01"},
             "entries": [{**record, "class_no": "", "block_identity": "annex", "tables": [{"index": 0, "cells": []}],
                          "attachment_ordinal": 1, "block_index": 0}]}
    pages = [
        render_index_page([], "", coverage={"sources": [], "benefit_members": []}, coverage_bytes=b"{}", collected="20261208"),
        criteria_page(record, [record], "criteria/item.html", coverage_members={}, collected="20261208"),
        target_page(target, "pregabalin", lookup={}, products={}, permits={}, hira_records={}, fetched_on="",
                    mfds_checked="", collected="20261208")[1],
        *(page for _, page in annex_pages([annex], "", coverage=True, collected="20261208")),
    ]
    for page in pages:
        assert page.count('data-collected="20261208"') == 1 and page.count(notice) == 1
    assert 'data-collected=""' in criteria_page(record, [record], "criteria/item.html", coverage_members={})


@pytest.fixture
def series_inputs():
    marker = "PRIVATE_BOOK_SENTINEL_7141"
    derived = "private-book-derived-token-7141"
    benefit = series_document({
        "item_id": "mohw_benefit:" + "1" * 24, "revision_id": "2" * 16, "title": "코일\n 색전술",
        "path": ["Ⅲ. 치료재료", "4. 처치 및 수술료 등"], "text": "고시 원문",
        "action": "변경", "status": "in_force", "valid_from": "20260101", "valid_to": None,
        "source": {"attachment_sha256": "3" * 64, "attachment_ordinal": 1,
                   "sequence": "2100000280000", "notice_no": "2026-2", "issued": "20260101",
                   "url": "https://www.law.go.kr/admRulInfoP.do?admRulSeq=2100000280000",
                   "locator": {"table": 1, "rows": [2, 3]}, "unverified_from": "20261201"},
    }, "mohw_benefit", attachment_name="공식 붙임")
    common = dict(unplaced=0, unclassified=0, start_unknown=0, end_unknown=0, partial=0,
                  published_end_unknown=0, ledger_rows=1)
    notes = {"mohw_benefit": dict(common, first_issued="20180101", checked_through="20261130")}
    documents = [benefit]
    for series, (_, url, digest, offset, _) in BOOKS.items():
        notes[series] = common
        documents.append(series_document({
            "item_id": "a" * 24, "revision_id": digest[:16], "title": "공개 책자 항목", "path": ["공개 분류"],
            "text": f"{marker}\n{derived}", "action": "baseline", "status": "snapshot",
            "valid_from": None, "valid_to": None,
            "source": {"attachment_sha256": digest, "notice_no": None, "url": url,
                       "locator": {"page": offset + 5}, "baseline_date": "20260701", "end_unknown": True},
        }, series))
    publication = PublicationRecords([], [])
    content, books = assemble_coverage(publication, documents, notes, page_slugs, as_of="20261206",
                                       reviewed_conflicts=[], reviewed_successions=[])
    return content, books, SiteInputs([], [], {}, {}, "", None, documents, notes), (marker, derived)


def stage_fixture(staged, content, books, inputs):
    inputs = replace(inputs, coverage=content)
    approved = approved_output(inputs, books)
    build_output(staged, inputs)
    return approved


def test_build_preserves_legacy_indexes_and_withholds_book_body(tmp_path, series_inputs):
    content, books, inputs, sentinels = series_inputs
    baseline, staged = tmp_path / "baseline", tmp_path / "staged"
    build_output(baseline, inputs)
    approved = stage_fixture(staged, content, books, inputs)
    validate_staged(staged, content, books, approved, restricted=BookText())
    for name in ("search-index.json", "documents-index.json", "sitemap.xml"):
        assert (baseline / name).read_bytes() == (staged / name).read_bytes()
    assert sorted(p.name for p in (baseline / "criteria").iterdir()) == sorted(
        p.name for p in (staged / "criteria").iterdir())
    for path in staged.rglob("*"):
        if path.is_file():
            assert all(marker.encode() not in path.read_bytes() for marker in sentinels)
    view = json.loads(content)
    assert set(view) == {"schema_version", "build_id", "as_of", "sources", "benefit_members", "date_members"}
    assert all(row["kind"] == "snapshot" and row["proof"] == [{"checked_through": row["valid_from"]}]
               for row in view["date_members"])
    member, = view["benefit_members"]
    assert '<a href="../#mohw_benefit" data-coverage-link>' in (staged / member["page_path"]).read_text()
    assert member["title_display"] == "코일 색전술"
    assert member["valid_from"] == "20260101"
    assert member["proof"][0]["checked_through"] == "20261130"
    assert (staged / "coverage" / "phase1.json").read_bytes() == content
    home = (staged / "index.html").read_text()
    changes = (staged / "changes/index.html").read_text()
    feed = (staged / "changes/atom.xml").read_text()
    assert all(f'href="changes/{name}"' in home for name in ("index.html", "atom.xml"))
    assert '<time datetime="2026-01-01">' in changes
    assert '2026-01-01T00:00:00+09:00' in feed and feed.count("<entry>") == 1
    assert member["official_url"] in changes and member["official_url"] in feed
    assert f'<a href="{member["page_path"]}#revision-{member["revision_id"]}" data-coverage-link>코일 색전술</a>' in home
    for row, _ in books.values():
        assert f'<a href="{row["page_path"]}" data-coverage-link>{row["title"]}</a>' in home
    assert "보험급여 기준 이력에 적용" in (staged / Path(member["page_path"])).read_text()


def test_staged_index_matches_the_projection_of_a_notice_only_oncology_row(tmp_path, series_inputs):
    from drug_criteria.verify.series import apply_notice_dates

    url = "https://www.hira.or.kr/bbsDummy.do?pgmid=HIRAA030023010000&brdScnBltNo=4&brdBltNo=45662"
    notice = {"notice": "2026-232", "url": url, "sha256": "4" * 64, "attachment": 5, "valid_from": "20261101",
              "valid_to": None, "checked_through": "20261130", "earlier_unknown": False,
              "intervals": [["20261101", None]],
              "history": [{"effective_date": "20261101", "notice": "2026-232", "url": url, "kind": "문구 시행"}]}
    row = {"item_id": "Ⅰ/10/4.유지요법(maintenance)/3", "revision_id": "4" * 16, "title": "olaparib + bevacizumab",
           "path": ["Ⅰ. 항암요법", "주요 암종별 항암요법", "10. 난소암"], "text": "", "action": "baseline",
           "status": "snapshot", "valid_from": None, "valid_to": None,
           "source": {"notice_no": None, "url": url, "attachment_sha256": "4" * 64,
                      "locator": {"notice_attachment": 5}, "end_unknown": True}}
    apply_notice_dates(row, notice)
    _, _, inputs, _ = series_inputs
    documents = [*inputs.series_documents, series_document(row, "hira_onc")]
    content, books = assemble_coverage(PublicationRecords([], []), documents, inputs.series_notes, page_slugs,
                                       as_of="20261206", reviewed_conflicts=[], reviewed_successions=[])
    record, = [record for record, _ in books.values() if record["key"] == "hira_onc:" + row["item_id"]]
    assert record["class_no"] and record["cited_codes"] == ["2026-232"]
    inputs = replace(inputs, series_documents=documents)
    staged = tmp_path / "staged"
    approved = stage_fixture(staged, content, books, inputs)
    validate_staged(staged, content, books, approved, restricted=BookText())


def test_oncology_no_active_rows_without_published_intervals(tmp_path, series_inputs, monkeypatch):
    _, _, inputs, _ = series_inputs
    onc = inputs.series_documents[1]
    existing, = onc["entries"]
    version = onc["version"]
    digest = onc["attachments"][0]["sha256"]
    url = existing["source_url"].split("#")[0]
    book = {"item_id": "a" * 24, "revision_id": digest[:16], "title": existing["title"], "path": ["공개 분류"],
            "text": "책자 예시", "action": "baseline", "status": "snapshot", "valid_from": None,
            "valid_to": None, "source": {"attachment_sha256": digest, "notice_no": None, "url": url,
            "locator": {"page": 38}, "baseline_date": "20260701", "end_unknown": True}}
    from drug_criteria.verify import series as series_verify
    amendment_url = "https://www.hira.or.kr/bbsDummy.do?brdBltNo=45654"
    ledger = [
        {**book, "series": "hira_onc", "status": "in_force", "valid_from": "20260701", "valid_to": "20260801",
         "supersedes": None},
        {**book, "series": "hira_onc", "status": "in_force", "valid_from": "20260801", "action": "변경",
         "revision_id": "b" * 16, "supersedes": digest[:16],
         "source": {**book["source"], "url": amendment_url, "notice_no": "2026-88"}},
    ]
    monkeypatch.setattr(series_verify, "onc_book", lambda *args, **kwargs: ([book], 0, 0))
    monkeypatch.setattr(series_verify, "hira_origins", lambda *args: {(url, digest, None), (amendment_url, digest, None)})
    monkeypatch.setattr(series_verify, "read_jsonl", lambda path: iter(()) if "unplaced" in path.name else iter(ledger))
    documents, notes = load_series(tmp_path, "hira_onc")
    assert len(documents) == 1
    coverage, books = assemble_coverage(PublicationRecords([], []), documents, {"hira_onc": notes}, page_slugs,
                                        as_of="20261208")
    assert not json.loads(coverage)["date_members"]
    assert all(row["sequence"] == version["행정규칙일련번호"] for row, _ in books.values())
    html = criteria_page(
        {**existing, "sequence": version["행정규칙일련번호"], "notice_date": "", "notice_number": "", "effective_date": ""},
        [{**existing, "sequence": version["행정규칙일련번호"], "notice_date": "", "notice_number": "", "effective_date": ""}],
        "criteria/item.html", coverage_members={})
    assert '<span class="coverage-state">해당일 확인 불가</span>' in html


def test_oncology_monthly_and_atom_include_only_proved_notice_steps(tmp_path, series_inputs):
    _, _, inputs, _ = series_inputs
    onc = deepcopy(inputs.series_documents[1])
    entry, = onc["entries"]
    url = "https://www.hira.or.kr/bbsDummy.do?brdBltNo=45654"
    onc["version"].update(시행일자="20260901", 발령번호="2026-99")
    entry.update(notice_url=url, notice_checked_through="20261115", notice_earlier_unknown=True,
                 valid_to="20261101", notice_intervals=[["20260901", "20261101"], ["20261101", None, "종료"]],
                 notice_history=[
                     {"effective_date": day, "kind": kind, "notice": notice, "url": url}
                     for day, kind, notice in [("20260901", "최초 수록", "2026-99"), ("20261001", "문구 재수록", "2026-111"),
                                               ("20261101", "삭제", "2026-120"), ("20261201", "변경", "2026-121")]
                 ])
    notes = {"hira_onc": inputs.series_notes["hira_onc"]}
    data, books = assemble_coverage(PublicationRecords([], []), [onc], notes, page_slugs, as_of="20261208")
    public = tmp_path / "public"
    staged = stage_fixture(public, data, books, replace(inputs, series_documents=[onc], series_notes=notes))
    validate_staged(public, data, books, staged, restricted=BookText())
    html = (public / "changes/index.html").read_text()
    feed = ElementTree.parse(public / "changes/atom.xml")
    events = feed.findall("{*}entry")
    assert len(events) == html.count("<time ") == 2
    for event, notice, label in zip(events, ("2026-120", "2026-99"), ("삭제", "시행"), strict=True):
        assert f" {label} · HIRA 항암요법 · {notice}" in event.findtext("{*}summary")
        link = event.find("{*}link[@rel='alternate']").get("href")
        anchor = link.rsplit("#", 1)[1]
        row, _ = next(iter(books.values()))
        assert anchor in html and f'id="{anchor}"' in (public / row["page_path"]).read_text()
        assert event.find("{*}link[@rel='related']").get("href") == url



def test_corroborated_bladder_pressure_date_survives_coverage_assembly(series_inputs):
    _, _, inputs, _ = series_inputs
    book = deepcopy(next(doc for doc in inputs.series_documents if doc["entries"][0]["series"] == "hira_guideline"))
    entry, = book["entries"]
    entry.update(title="방광내압 및 요누출압 측정시 검사방법")
    book["version"]["시행일자"] = "20090101"
    notes = {"hira_guideline": {**inputs.series_notes["hira_guideline"],
                               "dated_book": {entry["block_identity"]: "20090101"}}}
    content, _ = assemble_coverage(PublicationRecords([], []), [book], notes, page_slugs, as_of="20261208")
    member, = json.loads(content)["date_members"]
    assert member_state(member, "20090101") == "시행 중"
    assert member_state(member, "20090102") == "해당일 확인 불가"
    assert member_state(member, "20260701") == "시행 중"


def test_guideline_popup_succession_reaches_monthly_and_atom(tmp_path, series_inputs, monkeypatch):
    _, _, inputs, sentinels = series_inputs
    _, book_url, digest, offset, _ = BOOKS["hira_guideline"]
    book = {"item_id": "a" * 24, "revision_id": digest[:16], "title": "공개 책자 항목", "path": ["공개 분류"],
            "text": sentinels[0], "action": "baseline", "status": "snapshot", "valid_from": "20240901",
            "valid_to": None, "source": {"attachment_sha256": digest, "notice_no": "2024-195", "url": book_url,
            "locator": {"page": offset + 5}, "baseline_date": "20260701", "end_unknown": True}}
    url = "https://www.hira.or.kr/rc/drug/insuadtcrtr/bbsView.do?brdBltNo="
    first, later = "a" * 16, "b" * 16
    rows, announcements, origins = [], [], set()
    raw = tmp_path / "raw_hira"
    raw.mkdir()
    for revision, day, notice, board in [(first, "20240901", "2024-195", "1"), (later, "20261201", "2026-269", "2")]:
        popup = "https://www.hira.or.kr/rc/insu/insuadtcrtr/InsuAdtCrtrPopup.do?sno=" + board
        raw_text = '<div class="view"><p>■ 개정전 공고번호(시행일)</p><p>공고 제2024-195호(2024.9.1.시행)</p></div>'
        artifact = revision + ".html"
        file_bytes = (raw_text if revision == later else '<div class="view">기준</div>').encode()
        (raw / artifact).write_bytes(file_bytes)
        checksum = sha256(file_bytes).hexdigest()
        origins.add((popup, checksum, None))
        announcements.append({"notice_no": notice, "url": url + board})
        rows.append({
            "series": "hira_guideline", "item_id": revision, "revision_id": revision, "title": "공개 책자 항목",
            "valid_from": day, "valid_to": None, "supersedes": None, "status": "in_force", "action": "baseline",
            "path": ["공개 분류"],
            "source": {"notice_no": notice, "announcement_url": url + board, "url": popup,
                       "attachment_sha256": checksum, "locator": {
                           "date_basis": "관련근거와 일치하는 본문 시행일자", "artifact": artifact}},
            "text": sentinels[0],
        })
    (raw / "guideline_amendment.json").write_text(json.dumps(announcements))
    from drug_criteria.verify import series as series_verify
    monkeypatch.setattr(series_verify, "guideline_book", lambda *args: ([book], 0))
    monkeypatch.setattr(series_verify, "hira_origins", lambda *args: origins)
    monkeypatch.setattr(series_verify, "read_jsonl", lambda path: iter(()) if "unplaced" in path.name else iter(rows))
    documents, notes = load_series(tmp_path, "hira_guideline")
    assert len(documents) == 3
    notes = {"hira_guideline": notes}
    coverage, books = assemble_coverage(PublicationRecords([], []), documents, notes, page_slugs, as_of="20261208")
    members = {row["revision_id"]: row for row in json.loads(coverage)["date_members"]}
    assert member_state(members[f"2024-195:{first}"], "20240901") == "시행 중"
    assert member_state(members[f"2024-195:{first}"], "20261201") == "종료"
    assert member_state(members[f"2026-269:{later}"], "20261201") == "시행 중"
    assert member_state(members[f"2026-269:{later}"], "20261202") == "해당일 확인 불가"
    public = tmp_path / "public"
    approved = stage_fixture(public, coverage, books, replace(inputs, series_documents=documents, series_notes=notes))
    validate_staged(public, coverage, books, approved, restricted=BookText())
    for path in ("changes/index.html", "changes/atom.xml"):
        page = (public / path).read_text()
        assert url + "2" in page
        assert later in page
        assert all(marker not in page for marker in sentinels)


def test_corrected_attachment_diff_uses_ledger_predecessor():
    record = {"title": "예시", "class_no": "219", "class_header": "", "action": "변경",
              "notice_date": "20220301", "notice_number": "2022-56", "sequence": "10", "attachment_ordinal": 3,
              "effective_date": "20220301", "identity": "item", "body": "수정"}
    original = {**record, "attachment_ordinal": 4, "body": "수정 전"}
    older = {**record, "notice_number": "2019-171", "sequence": "05", "body": "이전 시행 기준"}
    first, later = "bfde94d34055cad8", "31f413e8cefc017b"
    member = {"kind": "operative", "valid_from": "20220301", "valid_to": None, "unverified_from": None, "proof": []}
    coverage = {("item", "10", 3): {**member, "ledger_revision_id": later, "supersedes": first},
                ("item", "05", 3): {**member, "ledger_revision_id": first, "supersedes": None}}
    html = criteria_page(record, [record, original, older], "criteria/item.html", coverage_members=coverage)
    assert re.findall(r'data-diff-previous="([^"]+)"', html) == [f"revision-{first}"]


def test_benefit_comparison_marks_partial_wording_without_requiring_a_prior_start():
    item = "mohw_benefit:item"
    revision = {"title": "뇌 SPECT", "class_no": "219", "class_header": "", "action": "변경",
                "notice_date": "20230401", "notice_number": "2023-56", "sequence": "210:new",
                "effective_date": "20230401", "identity": item, "body": "개정 후 검사 기준",
                "series": "mohw_benefit", "series_label": "보험급여", "source_url": "https://www.law.go.kr/",
                "valid_to": None}
    prior = {**revision, "sequence": "210:prior", "effective_date": "", "body": "개정 전 검사 기준"}
    date = {"kind": "operative", "valid_from": "20230401", "valid_to": None,
            "unverified_from": None, "proof": [], "title_display": revision["title"]}
    members = {(item, "new"): date, (item, "prior"): {**date, "kind": "observation", "valid_from": None}}

    def render(previous):
        return criteria_page(revision, [revision, previous], "criteria/brain-spect.html", coverage_members=members)

    complete = render(prior)
    assert "data-diff-previous" in complete
    assert "data-operative-incomplete>" not in complete
    partial = render({**prior, "partial": True})
    assert partial.count("data-operative-incomplete>") == 1


def test_atom_revision_href_stays_bound_when_an_amendment_is_inserted():
    from drug_criteria.site.changes import revision_changes
    first = {"sequence": "1", "attachment_ordinal": 3, "identity": "item", "title": "기준", "action": "변경",
             "notice_number": "2026-117"}
    later = {**first, "sequence": "2", "notice_number": "2026-242"}
    member = {"kind": "operative", "valid_from": "20260601", "valid_to": None, "unverified_from": None,
              "proof": [{"checked_through": "20261208"}], "official_url": "https://www.law.go.kr/first",
              "ledger_revision_id": "a" * 16}
    members = {("item", "1", 3): member, ("item", "2", 3): {**member, "valid_from": "20261201",
                "official_url": "https://www.law.go.kr/later", "ledger_revision_id": "b" * 16}}
    catalog = [{"path": "criteria/item.html"}]

    def first_link(rows):
        feed = ElementTree.fromstring(atom_feed(revision_changes([rows], catalog, members, "20261208"), "20261208"))
        entries = feed.findall("{http://www.w3.org/2005/Atom}entry")
        return entries[-1].find("{http://www.w3.org/2005/Atom}link").attrib["href"]

    assert first_link([first]) == first_link([later, first])
    assert first_link([later, first]).endswith("#revision-" + "a" * 16)


def test_stage_rejects_added_search_derivative_and_changed_coverage(tmp_path, series_inputs):
    content, books, inputs, _ = series_inputs
    staged = tmp_path / "staged"
    approved = stage_fixture(staged, content, books, inputs)
    search_index = staged / "search-index.json"
    original = search_index.read_bytes()
    rows = json.loads(original)
    target = next(row for row in rows if row.get("link_only"))
    target["derived_tokens"] = ["synthetic-restricted"]
    search_index.write_text(json.dumps(rows))
    with pytest.raises(ValueError, match="search-index.json"):
        validate_staged(staged, content, books, approved, restricted=BookText())
    search_index.write_bytes(original)
    (staged / "coverage" / "phase1.json").write_bytes(content + b" ")
    with pytest.raises(ValueError, match="coverage/phase1.json"):
        validate_staged(staged, content, books, approved, restricted=BookText())


@pytest.fixture
def coil_inputs(series_inputs):
    _, _, inputs, _ = series_inputs
    template = inputs.series_documents[0]
    procedure = "581fa3f5d53ade2d68e7b0a5"
    material = "aebc706a0beb11d804f2c1dc"
    revisions = [
        (procedure, "cc6b80bb09bea8ed", "Ⅰ. 행위", "20190801", ""),
        (material, "15004de20c70c07f", "Ⅲ. 치료재료", "20191101", ""),
        (material, "97093d97f8627b0f", "Ⅲ. 치료재료", "", "20191101"),
    ]
    documents = [{
        **template,
        "version": {**template["version"], "행정규칙일련번호": f"2100000280000:{revision}",
                    "시행일자": start},
        "entries": [{**template["entries"][0], "block_identity": f"mohw_benefit:{item}",
                     "class_header": domain, "title": "Detachable coil의 급여기준",
                     "valid_to": end}],
    } for item, revision, domain, start, end in revisions]
    succession, = json.loads(BENEFIT_SUCCESSIONS.read_bytes())
    evidence = succession["source"]
    reviewed = [{"revision_ids": [revisions[0][1], revisions[1][1]], "start": succession["effective"],
                 "end": "20261130", "source": deepcopy(evidence), "reviewed_on": succession["reviewed_on"]}]
    for document, source in zip(documents, [*evidence["revisions"], evidence["revisions"][1]]):
        _, _, revision = document["version"]["행정규칙일련번호"].partition(":")
        document["version"].update(발령번호=source["notice_number"],
                                   행정규칙일련번호=f'{source["version_id"]}:{revision}')
        document["entries"][0].update(
            source_url=f'https://www.law.go.kr/admRulInfoP.do?admRulSeq={source["version_id"]}',
            attachment_ordinal=source["attachment_ordinal"], source_locator=deepcopy(source["locator"]),
            unverified_from=None,
        )
        document["attachments"] = [{**document["attachments"][0], "ordinal": source["attachment_ordinal"],
                                    "sha256": source["attachment_sha256"]}]
    documents[1]["checked_instructions"] = [deepcopy(evidence["instruction"])]
    return inputs, documents, reviewed, revisions


def test_unreviewed_coil_conflict_preserves_published_histories(tmp_path, coil_inputs):
    inputs, documents, reviewed, revisions = coil_inputs
    content, _ = assemble_coverage(PublicationRecords([], []), documents, inputs.series_notes, page_slugs,
                                   as_of="20261206", reviewed_conflicts=reviewed, reviewed_successions=[])
    members = {member["revision_id"]: member for member in json.loads(content)["benefit_members"]}
    build_output(tmp_path / "public", replace(inputs, series_documents=documents, coverage=content))
    for item, revision, _, _, _ in revisions:
        member = members[revision]
        assert member["page_path"] == f"criteria/mohw-benefit-{item}.html"
        assert (tmp_path / "public" / member["page_path"]).is_file()
    old, new, observation = (members[revision] for _, revision, _, _, _ in revisions)
    assert member_state(old, "20191031") == "시행 중"
    assert member_state(new, "20191031") == "해당일 확인 불가"
    assert member_state(old, "20191101") == member_state(new, "20191101") == "이력 상충"
    for member in (old, new):
        assert member_state(member, "20261130") == "이력 상충"
        assert member_state(member, "20261201") == "해당일 확인 불가"
    with pytest.raises(ValueError, match="이력 상충 근거"):
        assemble_coverage(PublicationRecords([], []), documents[:1], inputs.series_notes, page_slugs,
                          as_of="20261206", reviewed_conflicts=reviewed, reviewed_successions=[])
    assert all(member_state(observation, day) != "시행 중" for day in ("20191031", "20191101", "20200101"))
    assert 'data-conflicts=' in (tmp_path / "public" / old["page_path"]).read_text()


def test_coil_conflict_stays_unverified_after_review_when_notice_horizon_advances(coil_inputs):
    inputs, documents, reviewed, revisions = coil_inputs
    notes = deepcopy(inputs.series_notes)
    notes["mohw_benefit"]["checked_through"] = "20261202"
    content, _ = assemble_coverage(PublicationRecords([], []), documents, notes, page_slugs,
                                   as_of="20261206", reviewed_conflicts=reviewed, reviewed_successions=[])
    members = {member["revision_id"]: member for member in json.loads(content)["benefit_members"]}
    for item, revision, _, _, _ in revisions[:2]:
        member = members[revision]
        assert member["page_path"] == f"criteria/mohw-benefit-{item}.html"
        assert member["proof"][0]["checked_through"] == "20261130"
        assert member_state(member, "20261130") == "이력 상충"
        assert all(member_state(member, day) == "해당일 확인 불가" for day in ("20261201", "20261202"))


@pytest.mark.parametrize("change", ["instruction", "left_attachment", "right_attachment", "old_locator"])
def test_coil_conflict_requires_exact_checked_evidence(coil_inputs, change):
    inputs, documents, reviewed, _ = coil_inputs
    if change == "instruction":
        reviewed[0]["source"]["instruction"]["locator"]["instruction"] = 999999
    elif change == "old_locator":
        documents[1]["entries"][0]["source_locator"]["old"]["cells"][0][1] = 7
    else:
        document = documents[0 if change == "left_attachment" else 1]
        document["attachments"][0]["sha256"] = "4" * 64
    with pytest.raises(ValueError, match="이력 상충 근거"):
        assemble_coverage(PublicationRecords([], []), documents, inputs.series_notes, page_slugs,
                          as_of="20261206", reviewed_conflicts=reviewed, reviewed_successions=[])


def test_reviewed_coil_succession_closes_procedure_and_links_existing_pages(tmp_path, coil_inputs):
    inputs, documents, reviewed, revisions = coil_inputs
    documents = [*documents, *inputs.series_documents]
    content, _ = assemble_coverage(PublicationRecords([], []), documents, inputs.series_notes, page_slugs,
                                   as_of="20261206", reviewed_conflicts=[])
    members = {member["revision_id"]: member for member in json.loads(content)["benefit_members"]}
    old, new, observation = (members[revision] for _, revision, _, _, _ in revisions)
    assert member_state(old, "20191031") == "시행 중"
    assert member_state(old, "20191101") == "종료"
    assert member_state(new, "20191031") == "시행 전"
    assert member_state(new, "20191101") == "시행 중"
    assert all(member_state(observation, day) != "시행 중" for day in ("20191031", "20191101", "20200101"))
    assert not any("conflicts" in member for member in members.values())
    procedure, material = (f"criteria/mohw-benefit-{item}.html" for item, *_ in revisions[:2])
    assert old["successor"] == {"item_id": new["item_id"], "revision_id": new["revision_id"],
                                "page_path": material + "#revision-" + new["revision_id"], "domain": "치료재료",
                                "title_display": "Detachable coil의 급여기준", "effective": "20191101"}
    assert old["valid_to"] == new["predecessor"]["effective"] == "20191101"
    assert new["predecessor"]["page_path"] == procedure + "#revision-" + old["revision_id"]
    assert "successor" not in observation and "predecessor" not in observation
    output, unadopted = tmp_path / "public", tmp_path / "unadopted"
    build_output(output, replace(inputs, series_documents=documents, coverage=content))
    plain, _ = assemble_coverage(PublicationRecords([], []), documents, inputs.series_notes, page_slugs,
                                 as_of="20261206", reviewed_conflicts=reviewed, reviewed_successions=[])
    build_output(unadopted, replace(inputs, series_documents=documents, coverage=plain))
    assert sorted(path.relative_to(output) for path in output.rglob("*")) == sorted(
        path.relative_to(unadopted) for path in unadopted.rglob("*"))
    procedure_page, material_page = ((output / path).read_text() for path in (procedure, material))
    assert ('data-relation="successor" data-effective="20191101" data-status="선택한 진료일에는 이 기준이 '
            '종료되고 치료재료 기준으로 이어졌습니다.">2019-11-01부터 이어지는 기준: <a href="mohw-benefit-'
            f'{revisions[1][0]}.html#revision-{revisions[1][1]}" data-coverage-link>Detachable coil의 급여기준 · 치료재료</a>'
            ) in procedure_page
    assert ('data-relation="predecessor" data-effective="20191101" data-status="선택한 진료일은 이 기준의 '
            '시행 전입니다. 이전 행위 기준을 확인하세요.">2019-11-01 이전 기준: <a href="mohw-benefit-'
            f'{revisions[0][0]}.html#revision-{revisions[0][1]}" data-coverage-link>Detachable coil의 급여기준 · 행위</a>'
            ) in material_page
    assert 'data-start="20190801" data-end="20191101"' in procedure_page
    for page in (procedure_page, material_page):
        assert page.index('id="criterion-date-status"') < page.index("data-succession") < page.index(
            "data-criterion-edition")
        assert "querySelectorAll('[data-succession]')" in page
    others = [path for path in (output / "criteria").iterdir()
              if path.name not in {Path(procedure).name, Path(material).name}]
    assert others and all("data-succession" not in path.read_text() for path in others)


@pytest.mark.parametrize("change", ["prior_hash", "revised_hash", "instruction_hash", "document_hash",
                                    "locator", "observation", "path", "conflict", "prior_end", "later_prior_end",
                                    "extra_field", "uncovered"])
def test_reviewed_coil_succession_fails_closed_on_changed_evidence(coil_inputs, change):
    inputs, documents, reviewed, _ = coil_inputs
    succession, = json.loads(BENEFIT_SUCCESSIONS.read_bytes())
    conflicts = []
    if change == "prior_hash":
        succession["source"]["revisions"][0]["attachment_sha256"] = "4" * 64
    elif change == "revised_hash":
        succession["source"]["revisions"][1]["attachment_sha256"] = "4" * 64
    elif change == "instruction_hash":
        succession["source"]["instruction"]["attachment_sha256"] = "4" * 64
    elif change == "document_hash":
        documents[2]["attachments"][0]["sha256"] = "4" * 64
    elif change == "locator":
        succession["source"]["revisions"][1]["locator"]["new"]["cells"][0][1] = 7
    elif change == "observation":
        documents[2]["entries"][0]["body"] = "다른 본문"
    elif change == "path":
        succession["applicability"]["historical_paths"]["97093d97f8627b0f"] = (
            "criteria/mohw-benefit-aebc706a0beb11d804f2c1dc.html#revision-3")
    elif change == "prior_end":
        documents[0]["entries"][0]["valid_to"] = "20191001"
    elif change == "later_prior_end":
        documents[0]["entries"][0]["valid_to"] = "20200101"
    elif change == "extra_field":
        succession["note"] = "검토 메모"
    elif change == "conflict":
        conflicts = reviewed
    successions = [] if change == "uncovered" else [succession]
    with pytest.raises(ValueError, match="승계"):
        assemble_coverage(PublicationRecords([], []), documents, inputs.series_notes, page_slugs,
                          as_of="20261206", reviewed_conflicts=conflicts, reviewed_successions=successions)


@pytest.fixture
def staged_coverage(tmp_path, series_inputs):
    _, _, inputs, _ = series_inputs
    drug = normalized_document()
    hira = normalized_document()
    hira["entries"] = [dict(hira["entries"][0], block_identity="reviewed-criterion")]
    hira["attachments"][0]["hira_url"] = "https://www.hira.or.kr/rc/"
    inputs = replace(inputs, documents=[drug], hira_documents=[hira])
    content, books = assemble_coverage(PublicationRecords([drug], [hira]), inputs.series_documents,
                                       inputs.series_notes, page_slugs, as_of="20261206", reviewed_conflicts=[],
                                       reviewed_successions=[])
    approved = stage_fixture(tmp_path / "public", content, books, inputs)
    validate_staged(tmp_path / "public", content, books, approved, restricted=BookText())
    folder = tmp_path / "public" / "coverage"
    sources = {row["id"]: row for row in json.loads((folder / "phase1.json").read_bytes())["sources"]}
    return sources, (folder / "index.html").read_text()


def test_staged_coverage_preserves_populated_modes(staged_coverage):
    sources, _ = staged_coverage
    assert {key: (sources[key]["published_count"], sources[key]["status"], sources[key]["publish_mode"])
            for key in ("37382", "2105208", "hira-criteria", "hira-oncology", "hira-guideline", "hira-material-file")} == {
        "37382": (1, "published", "full"), "2105208": (1, "published", "full"),
        "hira-criteria": (1, "published", "full"), "hira-oncology": (1, "link", "link"),
        "hira-guideline": (1, "link", "link"), "hira-material-file": (0, "link", "link"),
    }
    empty = json.loads(assemble_coverage(PublicationRecords([], []), [], {}, page_slugs)[0])
    assert next(row["publish_mode"] for row in empty["sources"] if row["id"] == "37382") == "uncollected"


def test_staged_book_editions_are_bound_to_approved_pdfs(staged_coverage):
    sources, page = staged_coverage
    for series, edition in (("hira_onc", "2025년 12월판"), ("hira_guideline", "2026년 7월판")):
        family, url, digest, _, _ = BOOKS[series]
        row = sources[family]
        assert (row["edition"], row["edition_url"], row["edition_sha256"], row["baseline_date"]) == (
            edition, url, digest, "20260701")
        assert edition in page


def test_stage_rejects_book_text_in_plain_paragraph_and_extra_download(tmp_path, series_inputs):
    content, books, inputs, (marker, _) = series_inputs
    staged = tmp_path / "staged"
    approved = stage_fixture(staged, content, books, inputs)
    row, _ = next(iter(books.values()))
    page = staged / row["page_path"]
    original = page.read_text()
    page.write_text(original.replace("</main>", f"<p>{marker}</p></main>"))
    with pytest.raises(ValueError, match="criteria/"):
        validate_staged(staged, content, books, approved, restricted=BookText())
    page.write_text(original)
    (staged / "download.txt").write_text(marker)
    with pytest.raises(ValueError, match="파일 목록"):
        validate_staged(staged, content, books, approved, restricted=BookText())


def test_same_title_reporting_and_mri_revisions_keep_independent_states(series_inputs):
    _, _, inputs, _ = series_inputs
    reporting = "임종실에 대한 현황 신고"
    mri = "뇌, 뇌혈관, 경부혈관 자기공명영상진단(MRI) 급여기준"
    cases = [
        ("6b4b17e6acbdbc42", "b8184efb0d83415f2c9ec76d", reporting, "Ⅰ. 행위",
         "2100000245276", "20240801", "", "20240801", "시행 중"),
        ("618b8f2850aff897", "e7fc6772ffc7d9aa98ebc1c2", reporting, "Ⅵ. 요양병원",
         "2100000245276", "20240801", "", "20240801", "시행 중"),
        ("0692ca17b4a8f7e3", "90cf5bbf8e705bad75b1f754", mri, "Ⅰ. 행위",
         "2100000234074", "20240101", "", "20240101", "시행 중"),
        ("6ed85d8f72e89c57", "b4e173a36539fcdf7bc08c83", mri, "Ⅰ. 행위",
         "2100000187059", "20200401", "20231001", "20240101", "해당일 확인 불가"),
    ]
    template = inputs.series_documents[0]
    documents = [{
        **template,
        "version": {**template["version"], "행정규칙일련번호": f"{sequence}:{revision}", "시행일자": start},
        "entries": [{**template["entries"][0], "block_identity": f"mohw_benefit:{item}",
                     "title": title, "class_header": domain, "unverified_from": unverified,
                     "source_url": f"https://www.law.go.kr/admRulInfoP.do?admRulSeq={sequence}"}],
    } for revision, item, title, domain, sequence, start, unverified, _, _ in cases]
    content, _ = assemble_coverage(PublicationRecords([], []), documents, inputs.series_notes, page_slugs,
                                   as_of="20261206", reviewed_conflicts=[], reviewed_successions=[])
    members = {row["revision_id"]: row for row in json.loads(content)["benefit_members"]}
    for revision, *_, day, state in cases:
        assert "conflicts" not in members[revision]
        assert member_state(members[revision], day) == state
    assert member_state(members["6ed85d8f72e89c57"], "20230930") == "시행 중"
    assert member_state(members["6ed85d8f72e89c57"], "20231001") == "해당일 확인 불가"


@pytest.mark.parametrize("surface", [
    "index.html", "coverage/index.html", "benefit history", "annex history", "search-index.json",
    "drug search row", "documents-index.json", "coverage/phase1.json", "mfds/grams/0.json", "sitemap.xml",
])
def test_stage_rejects_book_content_in_existing_publication_surfaces(tmp_path, series_inputs, surface):
    _, _, inputs, sentinels = series_inputs
    drug = normalized_document()
    drug["entries"][1]["tables"] = [{
        "index": 0, "rows": 1, "cols": 1,
        "cells": [{"row": 0, "col": 0, "rowSpan": 1, "colSpan": 1, "text": "별지"}],
    }]
    inputs = replace(inputs, documents=[drug])
    content, books = assemble_coverage(PublicationRecords([drug], []), inputs.series_documents,
                                       inputs.series_notes, page_slugs, as_of="20261206", reviewed_conflicts=[],
                                       reviewed_successions=[])
    staged = tmp_path / "staged"
    approved = stage_fixture(staged, content, books, inputs)
    validate_staged(staged, content, books, approved, restricted=BookText())
    if surface == "benefit history":
        path = staged / json.loads(content)["benefit_members"][0]["page_path"]
    elif surface == "annex history":
        path, = (staged / "criteria").glob("annex-*.html")
    else:
        path = staged / ("search-index.json" if surface == "drug search row" else surface)
    original = path.read_bytes()
    for token in sentinels:
        if path.suffix == ".html":
            path.write_bytes(original.replace(b"</main>", f"<p>{token}</p></main>".encode()))
        elif surface in ("search-index.json", "drug search row", "documents-index.json"):
            rows = json.loads(original)
            series = {"search-index.json": "mohw_benefit"}.get(surface)
            target = next(row for row in rows if row.get("series") == series)
            target["body"] += token
            path.write_bytes((json.dumps(rows, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n").encode())
        else:
            path.write_bytes(original + token.encode())
        with pytest.raises(ValueError, match="게시 파일 내용"):
            validate_staged(staged, content, books, approved, restricted=BookText())


BOOK_SENTENCE = (
    "검토용 책자에서 가져온 이 예시 문장은 게시 기준이 아니며 의도적으로 검색 색인과 "
    "수록 범위 페이지에서 차단하는 회귀 테스트를 위해 충분한 길이로 작성했습니다."
)


@pytest.mark.parametrize(("surface", "allowed"), [
    ("search-index.json", False),
    ("coverage/index.html", False),
    ("search-index.json", True),
    ("coverage/index.html", True),
])
def test_staged_gate_checks_book_text_when_both_output_passes_agree(tmp_path, series_inputs, monkeypatch, surface, allowed):
    _, _, inputs, _ = series_inputs
    drug = normalized_document()
    if allowed:
        drug["entries"][0]["body"] = BOOK_SENTENCE
    publication = PublicationRecords([drug], [])
    restricted = BookText()
    restricted.add("책자 서문 " + BOOK_SENTENCE + " 책자 설명")
    assert restricted.fingerprints
    restricted.allow(source_texts(publication.documents))
    inputs = replace(inputs, documents=publication.documents)
    content, books = assemble_coverage(publication, inputs.series_documents, inputs.series_notes,
                                       page_slugs, as_of="20261206", reviewed_conflicts=[],
                                       reviewed_successions=[])
    if surface == "search-index.json":
        build_index = site_build.build_index

        def polluted_index(*args, **kwargs):
            rows = build_index(*args, **kwargs)
            drug_row = next(row for row in rows if row["class_no"] and not row.get("series"))
            drug_row["body"] = BOOK_SENTENCE
            return rows

        monkeypatch.setattr(site_build, "build_index", polluted_index)
    else:
        coverage_page = site_build.coverage_page

        def polluted_page(*args, **kwargs):
            return coverage_page(*args, **kwargs).replace("</main>", f"<p>{escape(BOOK_SENTENCE)}</p></main>")

        monkeypatch.setattr(site_build, "coverage_page", polluted_page)
    staged = tmp_path / "staged"
    approved = stage_fixture(staged, content, books, inputs)
    validate_staged(staged, content, books, approved, restricted=BookText())
    if allowed:
        validate_staged(staged, content, books, approved, restricted=restricted)
    else:
        with pytest.raises(ValueError, match=rf"^{re.escape(surface)}:[0-9]+$"):
            validate_staged(staged, content, books, approved, restricted=restricted)


@pytest.mark.parametrize(("path", "encode"), [
    ("search-lookup.json", lambda text: json.dumps({"terms": {text: [1, [0]]}}, ensure_ascii=False)),
    ("search-lookup.json", lambda text: json.dumps(
        {"terms": [[0, text[:35], 1, [0]], [35, text[35:], 1, [0]]]}, ensure_ascii=False)),
    ("sitemap.xml", lambda text: f"<root>{text}</root>"),
    ("assets/review.js", lambda text: 'const text = "' + "".join(f"\\u{ord(char):04x}" for char in text) + '";'),
    ("notes.txt", lambda text: text),
    ("index.html", lambda text: "<p>" + "".join(f"<span>&#{ord(char)};</span>" for char in text) + "</p>"),
])
def test_book_text_scan_decodes_staged_text_formats(tmp_path, path, encode):
    target = tmp_path / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(encode(BOOK_SENTENCE), encoding="utf-8")
    restricted = BookText()
    restricted.add(BOOK_SENTENCE)
    with pytest.raises(ValueError, match=rf"^{re.escape(path)}:[0-9]+$"):
        restricted.validate(tmp_path, [path])


def test_book_text_allows_sentences_quoted_from_published_permit_records(tmp_path):
    other = "심사 책자에만 있는 이 문장은 허가사항에 없으므로 게시 파일에 나타나면 차단되어야 하는 회귀 테스트용 예시입니다."
    restricted = BookText()
    restricted.add("책자 서문 " + BOOK_SENTENCE + " 책자 설명")
    restricted.add(other)
    restricted.allow(record_texts([{"item_seq": "1", "revisions": [{"ee": ["효능 " + BOOK_SENTENCE]}]}]))
    target = tmp_path / "mfds" / "items" / "1.json"
    target.parent.mkdir(parents=True)
    target.write_text(json.dumps({"revisions": [{"ee": [BOOK_SENTENCE]}]}, ensure_ascii=False), encoding="utf-8")
    restricted.validate(tmp_path, ["mfds/items/1.json"])
    target.write_text(json.dumps({"revisions": [{"ee": [other]}]}, ensure_ascii=False), encoding="utf-8")
    with pytest.raises(ValueError, match=r"^mfds/items/1\.json:[0-9]+$"):
        restricted.validate(tmp_path, ["mfds/items/1.json"])


def test_detail_uses_stable_revision_anchors_and_links_inside_collapsed_history(tmp_path, coil_inputs):
    inputs, documents, _, revisions = coil_inputs
    content, _ = assemble_coverage(PublicationRecords([], []), documents, inputs.series_notes, page_slugs,
                                   as_of="20261206", reviewed_conflicts=[])
    output = tmp_path / "public"
    build_output(output, replace(inputs, series_documents=documents, coverage=content))
    procedure = (output / f"criteria/mohw-benefit-{revisions[0][0]}.html").read_text()
    material = (output / f"criteria/mohw-benefit-{revisions[1][0]}.html").read_text()
    assert '<nav class="criterion-jump"' not in procedure
    assert '<a href="#criterion-current">기준</a>' in material
    assert '<a href="#criterion-history">개정 이력</a>' in material
    assert '<h2 tabindex="-1">기준</h2>' in material
    assert '<h2 tabindex="-1">개정 이력</h2>' in material
    current, history = material.split('<section id="criterion-history">')
    marker = '<details class="criterion-edition" data-criterion-edition'
    assert marker + " open>" in current
    assert marker + ">" in history
    for number, edition in enumerate((current, history), 1):
        summary, body = edition.split("</summary>", 1)
        assert f'id="revision-{number}"' in summary
        assert "Detachable coil의 급여기준" in summary
        assert "data-coverage-state" in summary
        assert 'target="_blank" rel="noopener">보건복지부 보험급여 고시 원문</a>' in body


def test_long_criterion_keeps_one_section_open_without_a_jump_menu():
    record = dict(title="시술 기준", class_no="", class_header="", sequence="1", action="기준",
                  notice_number="2026-1", effective_date="20260101", notice_date="20260101",
                  body="1. 급여대상\n" + "조건\n" * 250 + "나. 별도 산정")
    detail = criteria_page(record, [record], "criteria/one.html", coverage_members={})
    assert '<nav class="criterion-jump"' not in detail
    assert '<section id="criterion-current">' in detail
    assert '<details class="criterion-edition" data-criterion-edition open>' in detail
    assert detail.index("급여대상") < detail.index("별도 산정") < detail.index("</details>")

    detail = criteria_page(record, [record], "criteria/one.html", coverage_members={},
                           related=[("일반원칙", "general.html")], siblings=[("다른 기준", "sibling.html")])
    assert '<a href="#criterion-related">관련 근거</a>' in detail
    assert '<a href="#criterion-siblings">같은 분류의 급여기준</a>' in detail
    assert '<section id="criterion-related"><h2 tabindex="-1">관련 근거</h2>' in detail
    assert '<section class="siblings" id="criterion-siblings"><h2 tabindex="-1">같은 분류의 급여기준</h2>' in detail
    assert re.search(r'</section>\s*<section id="criterion-related">', detail)


def test_short_book_detail_keeps_only_the_approved_link_and_visible_date_evidence(tmp_path, series_inputs):
    content, books, inputs, sentinels = series_inputs
    output = tmp_path / "public"
    approved = stage_fixture(output, content, books, inputs)
    validate_staged(output, content, books, approved, restricted=BookText())
    for row, _ in books.values():
        detail = (output / row["page_path"]).read_text()
        assert '<nav class="criterion-jump"' not in detail
        assert 'id="revision-1"' in detail
        assert "시행일 미상" in detail and "해당일 확인 불가" in detail
        assert row["title"] not in detail.split("<summary>", 1)[1].split("</summary>", 1)[0]
        assert row["source_url"] in detail
        assert all(marker not in detail for marker in sentinels)


def _lookup_bytes(size):
    import secrets

    return json.dumps({"targets": [], "terms": {secrets.token_hex(size // 2): [1, []]}}).encode()


def test_build_validation_fails_closed_when_the_lookup_exceeds_its_gzip_limit(tmp_path, series_inputs):
    content, books, inputs, _ = series_inputs
    inputs = replace(inputs, coverage=content)
    for name, size, passes in (("small", 1_000, True), ("large", 1_000_000, False)):
        data = _lookup_bytes(size)
        staged = tmp_path / name
        approved = approved_output(inputs, books, lookup=lambda *args: data)
        build_output(staged, inputs, lookup=lambda *args: data)
        if passes:
            validate_staged(staged, content, books, approved, restricted=BookText())
        else:
            with pytest.raises(ValueError, match="한도 400,000바이트"):
                validate_staged(staged, content, books, approved, restricted=BookText())


def test_lookup_gzip_limit_is_400000_bytes():
    assert LOOKUP_GZIP_LIMIT == 400_000
    check_lookup_size(b"{}")
    with pytest.raises(ValueError, match="한도"):
        check_lookup_size(_lookup_bytes(1_000_000))


def test_rows_past_their_horizon_show_the_last_proven_state_with_its_date():
    from drug_criteria.contracts.coverage_dates import state_label

    cases = json.loads((Path(__file__).with_name("fixtures") / "proven_states.json").read_text(encoding="utf-8"))["cases"]
    for member, value, expected in cases:
        member = {"conflicts": [], **member}
        assert state_label(member, value) == expected, (member, value)
        assert member_state(member, value) == (expected if "까지" not in expected else "해당일 확인 불가")
