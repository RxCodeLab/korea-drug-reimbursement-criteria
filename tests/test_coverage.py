import json
import re
from copy import deepcopy
from dataclasses import replace
from datetime import datetime, timezone
from html import escape
from pathlib import Path

import pytest

from drug_criteria.contracts.coverage_dates import member_state, parse_date, serialize_date, today_kst
from drug_criteria.contracts.coverage_display import benefit_path, title_display
from drug_criteria.contracts.publication import PublicationRecords
from drug_criteria.site import build as site_build
from drug_criteria.site.build import approved_output, build_output
from drug_criteria.site.coverage import coverage_page
from drug_criteria.site.criterion import criteria_page
from drug_criteria.site.home import render_index_page
from drug_criteria.site.inputs import SiteInputs
from drug_criteria.site.urls import page_slugs
from drug_criteria.verify.book_text import BookText, record_texts, source_texts
from drug_criteria.verify.coverage import (
    BENEFIT_SUCCESSIONS, BOOKS, LOOKUP_GZIP_LIMIT, assemble_coverage, check_lookup_size, load_registry, validate_staged,
)
from drug_criteria.verify.series import series_document
from tests.site_test_support import normalized_document


def test_care_dates_use_korean_midnight_and_strict_calendar():
    assert today_kst(datetime(2026, 12, 5, 14, 59, tzinfo=timezone.utc)) == "20261205"
    assert today_kst(datetime(2026, 12, 5, 15, 0, tzinfo=timezone.utc)) == "20261206"
    assert serialize_date(parse_date("00040229")) == "00040229"
    for invalid in ("20260229", "20261301", "2026-12-06", "00000001", "２０２６１２０６", "20261206\n"):
        with pytest.raises(ValueError):
            parse_date(invalid)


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
    assert set(view) == {"schema_version", "build_id", "as_of", "sources", "benefit_members"}
    member, = view["benefit_members"]
    assert '<a href="../#mohw_benefit" data-coverage-link>' in (staged / member["page_path"]).read_text()
    assert member["title_display"] == "코일 색전술"
    assert member["valid_from"] == "20260101"
    assert member["proof"][0]["checked_through"] == "20261130"
    assert (staged / "coverage" / "phase1.json").read_bytes() == content
    home = (staged / "index.html").read_text()
    assert f'<a href="{member["page_path"]}#revision-1" data-coverage-link>코일 색전술</a>' in home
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
    assert member_state(new, "20191031") == "시행 전"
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
                                   as_of="20261206")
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
                                "page_path": material + "#revision-1", "domain": "치료재료",
                                "title_display": "Detachable coil의 급여기준", "effective": "20191101"}
    assert old["valid_to"] == new["predecessor"]["effective"] == "20191101"
    assert new["predecessor"]["page_path"] == procedure + "#revision-1"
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
            f'{revisions[1][0]}.html#revision-1" data-coverage-link>Detachable coil의 급여기준 · 치료재료</a>'
            ) in procedure_page
    assert ('data-relation="predecessor" data-effective="20191101" data-status="선택한 진료일은 이 기준의 '
            '시행 전입니다. 이전 행위 기준을 확인하세요.">2019-11-01 이전 기준: <a href="mohw-benefit-'
            f'{revisions[0][0]}.html#revision-1" data-coverage-link>Detachable coil의 급여기준 · 행위</a>'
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
                                   as_of="20261206")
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
