import json
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path

import pytest

from drug_criteria.contracts.coverage_dates import member_state, parse_date, serialize_date, today_kst
from drug_criteria.contracts.coverage_display import benefit_path, title_display
from drug_criteria.contracts.publication import PublicationRecords
from drug_criteria.site.build import build_output
from drug_criteria.site.inputs import SiteInputs
from drug_criteria.site.urls import page_slugs
from drug_criteria.verify.coverage import BOOKS, assemble_coverage, load_registry, validate_staged
from drug_criteria.verify.series import series_document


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
    for series, (_, url, digest, offset) in BOOKS.items():
        notes[series] = common
        documents.append(series_document({
            "item_id": "a" * 24, "revision_id": digest[:16], "title": "공개 책자 항목", "path": ["공개 분류"],
            "text": f"{marker}\n{derived}", "action": "baseline", "status": "snapshot",
            "valid_from": None, "valid_to": None,
            "source": {"attachment_sha256": digest, "notice_no": None, "url": url,
                       "locator": {"page": offset + 5}, "baseline_date": "20260701", "end_unknown": True},
        }, series))
    publication = PublicationRecords([], [])
    content, books = assemble_coverage(publication, documents, notes, page_slugs, as_of="20261206")
    return content, books, SiteInputs([], [], {}, {}, "", None, documents, notes), (marker, derived)


def test_build_preserves_legacy_indexes_and_withholds_book_body(tmp_path, series_inputs):
    content, books, inputs, sentinels = series_inputs
    baseline, staged = tmp_path / "baseline", tmp_path / "staged"
    build_output(baseline, inputs)
    def semantic_builder(public, groups, catalog):
        assert not groups
        assert all(entry.get("series") for entry in catalog)
        (public / "semantic-test.json").write_text(json.dumps(groups))

    build_output(staged, replace(inputs, coverage=content), semantic_builder=semantic_builder)
    validate_staged(staged, content, books)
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
    assert member["title_display"] == "코일 색전술"
    assert member["valid_from"] == "20260101"
    assert member["proof"][0]["checked_through"] == "20261130"
    assert (staged / "coverage" / "phase1.json").read_bytes() == content
    assert "코일 색전술" in (staged / "index.html").read_text()
    assert "보험급여 기준 이력에 적용" in (staged / Path(member["page_path"])).read_text()


def test_stage_rejects_added_search_derivative_and_changed_coverage(tmp_path, series_inputs):
    content, books, inputs, _ = series_inputs
    staged = tmp_path / "staged"
    build_output(staged, replace(inputs, coverage=content))
    search_index = staged / "search-index.json"
    rows = json.loads(search_index.read_text())
    target = next(row for row in rows if row.get("link_only"))
    target["derived_tokens"] = ["synthetic-restricted"]
    search_index.write_text(json.dumps(rows))
    with pytest.raises(ValueError, match="검색 색인"):
        validate_staged(staged, content, books)
    (staged / "coverage" / "phase1.json").write_bytes(content + b" ")
    with pytest.raises(ValueError, match="지문"):
        validate_staged(staged, content, books)
