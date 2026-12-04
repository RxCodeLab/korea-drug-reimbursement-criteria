import json
import re
import shutil
import subprocess
from collections import Counter
from copy import deepcopy
from pathlib import Path

import pytest

from drug_criteria.search import indexes
from drug_criteria.site.assets import ASSETS
from drug_criteria.site.presentation.body import criterion_body_html
from drug_criteria.site.presentation.tables import browser_entry_fields
from drug_criteria.storage.normalized import load_normalized
from drug_criteria.parsing import annex_boundaries, criteria_annex
from drug_criteria.parsing import documents
from drug_criteria.ingest import drug as ingest
from drug_criteria.verify import runner as verify
from drug_criteria.parsing.outline import entry_trees, render_text, walk_nodes
from drug_criteria.ingest.outline_export import _form_cell_fact, export
from drug_criteria.parsing.table_grid import _comparison_columns, _table_is_criterion
from drug_criteria.contracts.table_text import fact_text, llm_view, parse_llm_view
from drug_criteria.contracts.table_records import table_grid, tables_with_paths, view_ranges
from drug_criteria.verify.tables import _verify_table_attachment


DRUGS = (
    "Metformin",
    "Sulfonylurea",
    "Meglitinide",
    "α-glucosidase inhibitor",
    "Thiazolidinedione",
    "DPP-IV inhibitor",
    "SGLT-2 inhibitor dapagliflozin",
    "SGLT-2 inhibitor ipragliflozin",
    "SGLT-2 inhibitor empagliflozin",
    "SGLT-2 inhibitor ertugliflozin",
    "SGLT-2 inhibitor enavogliflozin",
)
COVERED = (
    (1, 2, 3, 4, 5, 6, 7, 8, 9, 10),
    (0, 3, 4, 5, 6, 7, 8, 9),
    (0, 3, 4),
    (0, 1, 2),
    (0, 1, 2, 5),
    (0, 1, 4),
    (0, 1),
    (0, 1),
    (0, 1),
    (0, 1),
    (0,),
)
EXPECTED_PAIRS = [
    {"row_label": DRUGS[row], "column_label": DRUGS[column], "mark": "인정"}
    for row, columns in enumerate(COVERED) for column in columns
]


@pytest.fixture(scope="module")
def parsed_notice(tmp_path_factory):
    cache = {}
    root = tmp_path_factory.mktemp("notices")
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(ingest, "NORMALIZED", root)

        def parse(number):
            if number not in cache:
                source = next(ingest.RAW.glob(f"*_{number}/meta.json"))
                cache[number] = ingest._parse_version(source.parent, ingest._validate_meta(source))
            return cache[number]

        yield parse


@pytest.mark.parametrize("number", ["2024-55", "2026-117", "2026-242"])
def test_diabetes_matrix_golden(parsed_notice, number):
    notice = parsed_notice(number)
    criterion = next(entry for entry in notice["entries"] if entry["title"] == "당뇨병용제")
    [matrix] = [table for table in verify._walk_tables(criterion["tables"]) if table["shape"] == "matrix"]
    assert matrix["header_rows"] == [0, 1]
    assert matrix["row_labels"] == matrix["column_labels"] == list(DRUGS)
    assert matrix["pairs"] == EXPECTED_PAIRS
    cells = {(cell["row"], cell["col"]): cell for cell in matrix["cells"]}
    assert cells[0, 0]["rowSpan"] == cells[0, 0]["colSpan"] == 2
    assert cells[2, 2]["text"] == ""
    view = matrix["view"]
    text = criterion["body"][view["start"]:view["end"]]
    header, shape, *facts = text.splitlines()
    assert header.startswith("[표] 당뇨병용제 · ")
    assert header.endswith("2) 병용요법 > 가) 2제요법 > (3) 인정 가능 2제 요법")
    assert shape == "형태: 교차표 (행 약제 × 열 약제 → 표시), 빈칸은 표시 없음"
    expected = [
        f"{row} + {column}: {'인정' if x in COVERED[y] else '(빈칸)'}"
        for y, row in enumerate(DRUGS) for x, column in enumerate(DRUGS)
    ]
    assert facts == expected
    tree = next(tree for entry, tree in entry_trees(notice) if entry is criterion)
    assert any(node["kind"] == "table" and node["text"] == text for node in walk_nodes(tree))
    html, _ = criterion_body_html(criterion, False, "revision-1")
    assert re.search(r'<th id="revision-1-table-\d+-h\d+" data-first rowspan="2" colspan="2">', html)
    assert 'scope="colgroup"' not in html
    assert 'scope="rowgroup"' not in html
    header_ids = {key: " ".join(text.split())
                  for key, text in re.findall(r'<th id="([^"]+)"[^>]*>([^<]*)</th>', html)}
    marked_cells = re.findall(r'<td headers="([^"]+)"[^>]*><span class="table-check"', html)
    assert len(marked_cells) == len(EXPECTED_PAIRS)
    assert any({"SGLT-2 inhibitor", "Metformin"} <= {header_ids[key] for key in ids.split()} for ids in marked_cells)
    assert html.count('class="table-check"') == len(EXPECTED_PAIRS)
    assert not verify.table_errors(notice)


@pytest.mark.parametrize("number,title,index,geometry,first_cell", [
    ("2021-161", "Daptomycin 주사제", 1, (2, 2), "구  분"),
    ("2022-111", "경구용 만성 B형간염치료제", 0, (5, 4), "[일반원칙]"),
    ("2022-160", "Fexuprazan 경구제", 0, (2, 2), "구  분"),
    ("2022-181", "Onasemnogene abeparvovec 주사제", 1, (1, 1), "○ 급여개시일(2022.8.1.)"),
    ("2022-211", "Baricitinib 경구제", 0, (5, 4), "[142] 자격료법제"),
    ("2022-312", "고가의약품 급여관리에 관한 기준", 0, (2, 2), "구  분"),
    ("2024-211", "Nirmatrelvir+ Ritonavir 경구제", 3, (1, 1), "○ 기저질환 범위"),
    ("2026-242", "고가의약품 급여관리에 관한 기준", 2, (2, 2), "구  분"),
])
def test_real_tables_keep_owner_and_grid(parsed_notice, number, title, index, geometry, first_cell):
    notice = parsed_notice(number)
    entry = next(entry for entry in notice["entries"] if entry["title"].startswith(title))
    table = next(table for table in entry["tables"] if table["index"] == index)
    assert table["shape"] == "record"
    assert (table["rows"], table["cols"]) == geometry
    assert table["cells"][0]["text"].startswith(first_cell)
    assert not table_grid(table)[1]
    assert not verify.table_errors(notice)


def test_unplaced_table_does_not_discard_positioned_sibling():
    table = {
        "index": 0, "section": 0, "paragraph": 3, "control": 0,
        "rows": 1, "cols": 1, "cellCount": 1,
        "cells": [{"row": 0, "col": 0, "rowSpan": 1, "colSpan": 1, "text": "조건", "isHeader": False}],
    }
    missing = {**table, "index": 1, "paragraph": 7}
    extracted = documents._reconstruct_tables(
        [missing, table], [(None, "[142]"), (None, "시험약(품명: 제품)"), ((0, 3, 0), "")],
        preserve_prose=True
    )
    [entry], _ = ingest.split_annex(extracted)
    assert [item["index"] for item in entry["tables"]] == [0]
    assert extracted.tables[1].table["fallback"]
    assert "조건" in entry["body"]


def test_layout_table_rows_keep_their_criterion_and_nested_table(parsed_notice):
    notice = parsed_notice("2022-131")
    hbv = next(entry for entry in notice["entries"] if entry["title"] == "경구용 만성 B형간염치료제")
    antifungal = next(entry for entry in notice["entries"] if entry["title"] == "항진균제")
    [hbv_layout], [antifungal_layout] = hbv["tables"], antifungal["tables"]
    assert hbv_layout["index"] == antifungal_layout["index"] == 2
    assert hbv_layout["source_rows"] == [1]
    assert antifungal_layout["source_rows"] == [2]
    assert antifungal_layout["cells"][2]["text"].strip().endswith("항진균제")
    assert len(list(tables_with_paths(antifungal["tables"]))) == 1
    [(grid, path)] = list(tables_with_paths(hbv["tables"]))[1:]
    assert path == ({"table_index": 2}, {"table_index": 0, "row": 1, "column": 1})
    assert any("tenofovir" in cell["text"] for cell in grid["cells"])
    assert "[표]" in hbv["source_body"]
    assert not verify.table_errors(notice)
    html, _ = criterion_body_html(antifungal, False, "revision-1")
    assert "tenofovir" not in html


def test_comparison_tables_share_headers_and_references(parsed_notice):
    notice = parsed_notice("2022-111")
    parts = {
        (table["index"], entry["title"].split()[0]): table
        for entry in notice["entries"] if entry["attachment_ordinal"] == 2
        for table in entry.get("tables", ()) if table["index"] in {4, 12, 13}
    }
    assert {key: table["source_rows"] for key, table in parts.items()} == {
        (4, "Guselkumab"): [3], (4, "Ixekizumab"): [4], (4, "Secukinumab"): [5],
        (12, "난포자극호르몬"): [3], (12, "Menotrophin"): [4],
        (13, "Aflibercept"): [3], (13, "Ranibizumab"): [4],
    }
    assert all(table["header_rows"] == [0, 1, 2] for table in parts.values())
    for (index, _), table in parts.items():
        assert table["shared_footer_rows"] == [6 if index == 4 else 5]
        assert table["cells"][-1]["text"].startswith("※ 관련근거")


@pytest.mark.parametrize(("footer", "owners"), [
    ("※ Secukinumab에만 적용하는 추가 세부인정기준", {"Secukinumab"}),
    ("※ Guselkumab 및 Ixekizumab에 적용하는 추가 세부인정기준", {"Guselkumab", "Ixekizumab"}),
    ("Methotrexate 제제\n※ 상기 기준의 공통 병용약제 참고사항", {"Guselkumab", "Ixekizumab", "Secukinumab"}),
])
def test_comparison_footer_retains_only_applicable_owners(footer, owners):
    manifest = next(ingest.RAW.glob("*_2022-111/meta.json"))
    attachment = next(item for item in ingest._validate_meta(manifest)["attachments"] if item["ordinal"] == 2)
    source = documents._rhwp_json(manifest.parent / attachment["stored_name"], "export-tables")
    table = next(item for item in source["tables"] if item["index"] == 4)
    cell = next(cell for cell in table["cells"] if (cell["row"], cell["col"]) == (6, 0))
    cell["text"] = footer
    text = documents._reconstruct_tables([table], [(documents._table_position(table), "")])
    entries, record, _, _ = criteria_annex.parse_annex_entries(text, attachment)
    assert [entry["title"].split()[0] for entry in entries] == ["Guselkumab", "Ixekizumab", "Secukinumab"]
    assert {entry["title"].split()[0] for entry in entries
            if any(cell["text"] == footer for cell in entry["tables"][0]["cells"])} == owners
    _verify_table_attachment(manifest.parent, attachment, record, entries, extract=lambda *_args, **_kwargs: text)


def test_untitled_table_position_is_checked_independently_of_attachment(monkeypatch):
    manifest = next(ingest.RAW.glob("*_2024-211/meta.json"))
    attachment = next(item for item in ingest._validate_meta(manifest)["attachments"] if item["ordinal"] == 1)
    text = documents.extract_document(manifest.parent / attachment["stored_name"], attachment["format"], annex=True)
    attach = annex_boundaries._attach_tables

    def move_table(placements, owners):
        attach(placements, owners)
        if not placements:
            return
        original = next(entry for _, entry in owners if entry and entry["title"].startswith("Nirmatrelvir"))
        neighbor = next(entry for _, entry in owners if entry and entry["title"].startswith("Remdesivir"))
        table = next(table for table in original["tables"] if table["index"] == 3)
        original["tables"].remove(table)
        neighbor.setdefault("tables", []).append(table)

    monkeypatch.setattr(annex_boundaries, "_attach_tables", move_table)
    entries, record, _, _ = criteria_annex.parse_annex_entries(text, attachment)
    with pytest.raises(ValueError, match=r"표 3: 원본 문단 위치가 Remdesivir"):
        _verify_table_attachment(manifest.parent, attachment, record, entries, extract=lambda *_args, **_kwargs: text)


def test_qa_tables_stay_with_the_source_answers(parsed_notice):
    notice = parsed_notice("2022-312")
    owners = {}
    for entry in notice["entries"]:
        if entry["attachment_ordinal"] != 2:
            continue
        qa_tables = [table["index"] for table in entry.get("tables", ()) if table["index"] in {5, 6, 7}]
        if qa_tables:
            owners[entry["title"].split()[0]] = qa_tables
            assert "2종류 이상의 스타틴" in entry["body"]
            assert "최소 연속 4주 이상의 최대내약용량" in entry["body"]
    assert owners == {"Alirocumab": [5, 6, 7], "Evolocumab": [5, 6, 7]}
    assert not verify.table_errors(notice)


def test_comparison_table_with_symbol_only_revision_passes_table_gate():
    manifest = next(ingest.RAW.glob("*_2022-111/meta.json"))
    attachment = next(item for item in ingest._validate_meta(manifest)["attachments"] if item["ordinal"] == 2)
    source = documents._rhwp_json(manifest.parent / attachment["stored_name"], "export-tables")
    table = next(item for item in source["tables"] if item["index"] == 5)
    cell = next(cell for cell in table["cells"] if (cell["row"], cell["col"]) == (3, 2))
    cell["text"] = "○"
    text = documents._reconstruct_tables([table], [(documents._table_position(table), "")])
    entries, record, _, _ = criteria_annex.parse_annex_entries(text, attachment)
    [entry] = entries
    assert entry["title"].startswith("Sirolimus")
    assert entry["body"] == "○"
    _verify_table_attachment(manifest.parent, attachment, record, entries, extract=lambda *_args, **_kwargs: text)
    assert not verify.table_errors({"version": {"발령번호": "2022-111"}, "attachments": [{**attachment, **record}], "entries": entries})


def test_table_gate_reports_grid_missing_labels_and_directed_marks(parsed_notice):
    notice = deepcopy(parsed_notice("2026-242"))
    criterion = next(entry for entry in notice["entries"] if entry["title"] == "당뇨병용제")
    matrix = next(table for table in verify._walk_tables(criterion["tables"]) if table["shape"] == "matrix")
    matrix["cells"].pop()
    matrix["column_labels"][-1] = "enavogli flozin"
    matrix["pairs"].pop(10)
    errors = verify.table_errors(notice)
    assert any("비어 있는 좌표" in error for error in errors)
    assert any("행·열 라벨이 다릅니다" in error for error in errors)
    assert any("비대칭 2제 셀 Metformin + Sulfonylurea" in error for error in errors)


def test_revision_gate_checks_official_notice_text(parsed_notice):
    earlier = parsed_notice("2026-117")
    later = deepcopy(parsed_notice("2026-242"))
    criterion = next(entry for entry in later["entries"] if entry["title"] == "당뇨병용제")
    matrix = next(table for table in verify._walk_tables(criterion["tables"]) if table["shape"] == "matrix")
    matrix["pairs"].pop()
    assert not verify.revision_matrix_errors([earlier, later])
    for entry in later["entries"]:
        if entry["action"] == "notice":
            entry["body"] = entry["body"].replace("당뇨병용제", "다른 기준")
    [error] = verify.revision_matrix_errors([earlier, later])
    assert "2026-117호 → 2026-242호 당뇨병용제" in error

def test_merged_record_golden(parsed_notice):
    notice = parsed_notice("2019-171")
    entry = next(entry for entry in notice["entries"] if entry["title"].startswith("Ledipasvir + Sofosbuvir"))
    table = next(table for table in view_ranges(entry["tables"])
                 if table.get("containerPath") and table["index"] == 1)
    assert table["shape"] == "record"
    view = table["view"]
    text = entry["body"][view["start"]:view["end"]]
    assert text.splitlines()[1:4] == [
        "형태: 목록표 (열: 환자군, 환자군, 환자군, 투여 방법·기간)",
        "환자군: 유전자형 1형; 환자군: 이전 치료 경험이 없는 환자; 환자군: 간경변 없거나 대상성 간경변 있음; 투여 방법·기간: 이 약 12주",
        "환자군: 유전자형 1형; 환자군: 이전 치료 경험이 있는 환자; 환자군: 간경변 없음; 투여 방법·기간: 이 약 12주",
    ]
    grid = parse_llm_view(table, text, entry["title"], view["heading"])
    assert grid[1][0] == grid[2][0] == "유전자형 1형"
    html, _ = criterion_body_html(entry, False, "revision-1")
    assert 'data-first rowspan="2" colspan="1">유전자형' in html
    assert not verify.table_errors(notice)


def test_key_value_golden(parsed_notice):
    notice = parsed_notice("2022-56")
    entry = next(entry for entry in notice["entries"] if entry["title"].startswith("메르스 코로나바이러스"))
    table = next(table for table in view_ranges(entry["tables"]) if table["shape"] == "key-value")
    view = table["view"]
    text = entry["body"][view["start"]:view["end"]]
    assert text.splitlines()[1:] == [
        "형태: 항목표",
        "몸무게가 30kg 미만인 환자: 12mg/kg",
        "몸무게가 30kg 이상인 환자: 8mg/kg",
    ]
    assert parse_llm_view(table, text, entry["title"], view["heading"]) == [
        ["몸무게가 30kg 미만인 환자", "12mg/kg"],
        ["몸무게가 30kg 이상인 환자", "8mg/kg"],
    ]
    assert not verify.table_errors(notice)


def test_table_gate_uses_facts_in_the_published_body(parsed_notice):
    notice = deepcopy(parsed_notice("2026-242"))
    entry = next(entry for entry in notice["entries"] if entry["title"] == "당뇨병용제")
    entry["body"] = entry["body"].replace("Metformin + Metformin: (빈칸)", "Metformin + Metformin: (인정)", 1)
    assert any("LLM 표 왕복 검증 셀 불일치 (2, 2)" in error for error in verify.table_errors(notice))


def test_original_table_stays_out_of_body_and_browser_index(parsed_notice):
    notice = deepcopy(parsed_notice("2024-55"))
    entry = next(entry for entry in notice["entries"] if entry["title"].startswith("[별지 3]"))
    table = next(table for table in verify._walk_tables(entry["tables"]) if not table["view"]["inline"])
    facts = llm_view(table, entry["title"], table["view"]["heading"])
    assert facts not in entry["body"]
    html, _ = criterion_body_html(entry, False, "revision-1")
    assert '<details class="table-source"><summary>고시 원문 표</summary>' in html
    row = next(row for row in indexes.build_index([notice], presentation=browser_entry_fields) if row["key"] == entry["block_identity"])
    assert len(row["table_views"]) == len(view_ranges(entry["tables"]))
    assert "[표] " + entry["title"] not in row["body"]
    entry["body"] += "\n\n" + facts
    assert any("같은 셀 내용" in error for error in verify.table_errors(notice))


def test_browser_search_recovers_all_pre_b8_phrases():
    fixture = Path(__file__).parent / "fixtures/b8-search-phrases.json"
    rows = indexes.build_index(load_normalized(), presentation=browser_entry_fields)
    browser_rows = [
        indexes.browser_record(row, indexes.CRITERIA_INDEX_FIELDS if row["class_no"]
                                  else indexes.DOCUMENT_INDEX_FIELDS)
        for row in rows
    ]
    subprocess.run(["node", "-e", """
const assert = require('node:assert/strict');
const fs = require('node:fs');
const {searchableCriterion, searchTerms} = require(process.argv[1]);
const fixture = JSON.parse(fs.readFileSync(process.argv[2], 'utf8'));
const fixtureSequences = new Set(fixture.groups.flatMap(group => group.sequences));
const rows = JSON.parse(fs.readFileSync(0, 'utf8'))
    .filter(row => fixtureSequences.has(row.sequence)).map(searchableCriterion);
assert.equal(fixture.groups.flatMap(group => group.phrases).length, 94);
for (const {sequences, phrases} of fixture.groups) {
    const expected = sequences.map(sequence => [sequence, fixture.title]);
    for (const phrase of phrases) {
        const terms = searchTerms(phrase);
        const actual = rows.filter(row => terms.some(term => row.searchFields.some(field => field.includes(term))))
            .map(row => [row.sequence, row.title]).sort();
        assert.deepEqual(actual, expected, phrase);
    }
}
""", str(ASSETS / "search-core.js"), str(fixture)],
                   input=json.dumps(browser_rows, ensure_ascii=False).encode("utf-8"), check=True)


@pytest.fixture
def annex_publication(tmp_path, monkeypatch):
    raw = tmp_path / "raw"
    raw.mkdir()
    normalized = tmp_path / "normalized"
    normalized.mkdir()
    monkeypatch.setattr(ingest, "NORMALIZED", normalized)
    monkeypatch.setattr(verify, "RAW", raw)
    monkeypatch.setattr(verify, "NORMALIZED", normalized)
    monkeypatch.setattr(verify, "DATA", tmp_path)
    monkeypatch.setattr(verify, "validate_mfds_items", lambda: [])
    monkeypatch.setattr(verify, "_published_hira_rows", lambda *_: ([], []))
    monkeypatch.setattr(verify, "validate_class_names", lambda *_: [])
    monkeypatch.setattr(ingest, "DB_PATH", tmp_path / "criteria.db")
    monkeypatch.setattr(verify, "DB_PATH", ingest.DB_PATH)

    def publish_errors(notice):
        sequence = notice["version"]["행정규칙일련번호"]
        (tmp_path / "versions.json").write_text(json.dumps([notice["version"]]), encoding="utf-8")
        (normalized / f"{sequence}.json").write_text(json.dumps(notice), encoding="utf-8")
        ingest._rebuild_database([notice])
        assert verify.validate_database({sequence: notice}) == []
        return verify.validate()

    return raw, publish_errors


@pytest.mark.parametrize("duplicate", [False, True])
def test_publication_checks_complete_source_row_coverage(parsed_notice, annex_publication, duplicate):
    raw, publish_errors = annex_publication
    notice = deepcopy(parsed_notice("2022-184"))
    source = next(ingest.RAW.glob("*_2022-184/meta.json")).parent
    (raw / source.name).symlink_to(source, target_is_directory=True)
    entry = next(item for item in notice["entries"] if item["title"].startswith("Teriparatide 주사제"))
    [table] = entry["tables"]
    assert table["source_rows"] == [1]
    entry["tables"] = [table, deepcopy(table)] if duplicate else []
    expected = "중복=[1]" if duplicate else "누락=[1]"
    assert any("첨부 2 원본 표 행 귀속 오류: 표 3" in error and expected in error
               for error in publish_errors(notice))


@pytest.mark.parametrize("edit", ["both_bodies", "inside_source_range", "all_table_fields"])
def test_publication_rejects_table_source_tampering(parsed_notice, annex_publication, edit):
    raw, publish_errors = annex_publication
    notice = deepcopy(parsed_notice("2026-242"))
    source = next(ingest.RAW.glob("*_2026-242/meta.json")).parent
    (raw / source.name).symlink_to(source, target_is_directory=True)
    assert publish_errors(notice) == []
    entry = next(entry for entry in notice["entries"] if entry["title"] == "당뇨병용제")
    if edit == "both_bodies":
        for field in ("body", "source_body"):
            entry[field] = entry[field].replace("인정함", "제외함", 1)
    elif edit == "inside_source_range":
        matrix = next(table for table in view_ranges(entry["tables"]) if table["shape"] == "matrix")
        start, end = (matrix["view"][key] for key in ("source_start", "source_end"))
        entry["source_body"] = entry["source_body"][:start] + ("X" * (end - start)) + entry["source_body"][end:]
    else:
        ordinal = entry["attachment_ordinal"]
        for item in notice["entries"]:
            if item["attachment_ordinal"] == ordinal:
                item.pop("tables", None)
                item["body"] = item.pop("source_body", item["body"])
        record = next(item for item in notice["attachments"] if item["ordinal"] == ordinal)
        del record["table_count"], record["unattached_tables"]
    assert not verify.table_errors(notice)
    assert any("첨부에서 다시 파싱한 별지 항목" in error for error in publish_errors(notice))


@pytest.mark.parametrize("edit", ["delete_criterion", "change_body"])
def test_publication_rechecks_criteria_after_switch_to_pdf(annex_publication, edit):
    raw, publish_errors = annex_publication
    source = next(ingest.RAW.glob("*_2026-192/meta.json")).parent
    copy = raw / source.name
    shutil.copytree(source, copy)
    manifest_path = copy / "meta.json"
    manifest = ingest._validate_meta(manifest_path)
    [preferred] = [attachment for attachment in ingest.select_renditions(manifest["attachments"], copy)
                   if attachment["role"] == "annex"]
    assert preferred["format"] == "hwpx"
    manifest["attachments"].remove(preferred)
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    notice = ingest._parse_version(copy, ingest._validate_meta(manifest_path))
    [pdf] = [attachment for attachment in notice["attachments"]
             if attachment["role"] == "annex" and attachment["selected"]]
    assert pdf["format"] == "pdf"
    assert not pdf.get("table_count")
    criteria = [entry for entry in notice["entries"] if entry["attachment_ordinal"] == pdf["ordinal"]]
    assert len(criteria) == 2
    assert publish_errors(notice) == []
    criterion = next(entry for entry in criteria if entry["title"].startswith("Cinnamon bark dry ext."))
    if edit == "delete_criterion":
        notice["entries"].remove(criterion)
    else:
        criterion["body"] += "\n원문과 다른 문장"
    assert any("첨부에서 다시 파싱한 별지 항목" in error for error in publish_errors(notice))


@pytest.mark.parametrize("number", ["2022-160", "2022-312", "2024-55"])
def test_annex_keeps_original_cells_without_repeated_overlap_note(parsed_notice, number):
    notice = parsed_notice(number)
    entry = next(entry for entry in notice["entries"] if entry["title"].startswith("[별지 3]"))
    html, _ = criterion_body_html(entry, False, "revision-1")
    assert "본문에도 같은 서식이 있습니다." not in html
    assert re.search(r"사전심사\s*결과", html)
    assert html.count("비밀보장과 정보교환") >= 2


def test_outline_exports_non_inline_criterion_facts_with_nested_cell_path(parsed_notice, tmp_path, ingest_normalized):
    notice = parsed_notice("2024-186")
    sequence = notice["version"]["행정규칙일련번호"]
    normalized = tmp_path / "normalized"
    normalized.mkdir()
    (normalized / f"{sequence}.json").write_text(json.dumps(notice), encoding="utf-8")
    output = tmp_path / "outline"
    ingest_normalized(normalized, [notice])
    export(normalized, output)
    exported = json.loads((output / f"{sequence}.json").read_text())
    [record] = [record for record in exported["table_facts"] if "Item: Well; Score: 0" in record.get("facts", ())]
    assert record["notice_number"] == "2024-186"
    assert record["sequence"] == sequence
    assert record["attachment_ordinal"] == 3
    assert record["table_path"] == [
        {"table_index": 5}, {"row": 1, "column": 1, "table_index": 4}, {"row": 0, "column": 0, "table_index": 0},
    ]
    assert record["source_url"] == f"https://www.law.go.kr/LSW/admRulLsInfoP.do?admRulSeq={sequence}"
    entry = next(entry for entry in notice["entries"] if entry["block_identity"] == record["block_identity"])
    assert record["attachment_sha256"] == entry["attachment_sha256"]
    assert "Item: Well; Score: 0" not in entry["body"]
    tree = next(tree for tree in exported["entries"] if tree["front_matter"]["block_identity"] == record["block_identity"])
    assert render_text(tree) == entry["body"]
    assert "Item: Well; Score: 0" in (output / f"{sequence}.md").read_text()


def test_outline_form_distinguishes_merged_cell_from_identical_separate_cells(parsed_notice, tmp_path, ingest_normalized):
    notice = deepcopy(parsed_notice("2024-55"))
    sequence = notice["version"]["행정규칙일련번호"]
    path = [{"table_index": 51}, {"row": 0, "column": 0, "table_index": 0}]
    [table] = [table for entry in notice["entries"]
               for table, table_path in tables_with_paths(entry.get("tables", ())) if list(table_path) == path]
    cell = next(cell for cell in table["cells"] if (cell["row"], cell["col"]) == (2, 4))
    assert cell["colSpan"] == 5
    normalized = tmp_path / "normalized"
    normalized.mkdir()

    def render():
        (normalized / f"{sequence}.json").write_text(json.dumps(notice), encoding="utf-8")
        output = tmp_path / "outline"
        ingest_normalized(normalized, [notice])
        export(normalized, output)
        records = json.loads((output / f"{sequence}.json").read_text())["table_facts"]
        [record] = [record for record in records if record["table_path"] == path]
        markdown = (output / f"{sequence}.md").read_text()
        trace = "표 51 → 셀 (0, 0)의 표 0\n"
        return record, markdown.split(trace, 1)[1].split("\n### ", 1)[0]

    merged, merged_markdown = render()
    cell["colSpan"] = 1
    table["cells"].extend({**cell, "col": col} for col in range(5, 9))
    table["cellCount"] = len(table["cells"])
    separate, separate_markdown = render()
    assert merged.get("cells", merged.get("facts")) != separate.get("cells", separate.get("facts"))
    assert merged_markdown != separate_markdown
    assert [(item["row"], item["col"], item["rowSpan"], item["colSpan"])
            for item in merged["cells"] if item["text"] == cell["text"]] == [(2, 4, 1, 5)]
    assert [(item["row"], item["col"], item["rowSpan"], item["colSpan"])
            for item in separate["cells"] if item["text"] == cell["text"]] == [
        (2, col, 1, 1) for col in range(4, 9)
    ]
    assert merged_markdown.count(fact_text(cell["text"])) == 1
    assert separate_markdown.count(fact_text(cell["text"])) == 5
    assert f'- 행 3, 열 5–9: {fact_text(cell["text"])}' in merged_markdown


def test_outline_accounts_for_every_source_table(tmp_path, ingest_normalized):
    from drug_criteria.storage.normalized import load_normalized

    normalized = tmp_path / "normalized"
    shutil.copytree(ingest.NORMALIZED, normalized)
    output = tmp_path / "outline"
    ingest_normalized(normalized, load_normalized(normalized))
    export(normalized, output)
    sources = {}
    for manifest_path in ingest.RAW.glob("*/meta.json"):
        manifest = json.loads(manifest_path.read_text())
        sources[manifest["version"]["행정규칙일련번호"]] = manifest, manifest_path.parent

    def key(ordinal, digest, block, row, path):
        return ordinal, digest, block, row, json.dumps(path, sort_keys=True)

    for path in sorted(normalized.glob("*.json")):
        notice = json.loads(path.read_text())
        verify._normalized_provenance(notice, *sources[path.stem])
        assert not verify.table_errors(notice)
        exported = json.loads((output / path.name).read_text())
        records = exported["table_facts"]
        markdown = (output / f"{path.stem}.md").read_text()
        actual = {key(record["attachment_ordinal"], record["attachment_sha256"], record["block_identity"],
                      record["row_ordinal"], record["table_path"]): record for record in records}
        assert len(actual) == len(records)
        source_paths = set()
        for entry, tree in zip(notice["entries"], exported["entries"], strict=True):
            inline = Counter((tuple(node["source_lines"]), node["text"])
                             for node in walk_nodes(tree) if node["kind"] == "table" and node["text"].startswith("[표] "))
            for table, table_path in tables_with_paths(entry.get("tables", ())):
                source_path = entry["attachment_ordinal"], entry["attachment_sha256"], json.dumps(table_path, sort_keys=True)
                if not table["view"].get("source_title"):
                    for row in table.get("source_rows", [None]):
                        assert (*source_path, row) not in source_paths
                        source_paths.add((*source_path, row))
                identity = key(entry["attachment_ordinal"], entry["attachment_sha256"], entry["block_identity"],
                               entry.get("row_ordinal", 1), table_path)
                view = table["view"]
                if view["inline"]:
                    assert identity not in actual
                    start, end = view["start"], view["end"]
                    body = entry["body"]
                    line_range = body.count("\n", 0, start) + 1, body.count("\n", 0, end) + 1
                    node = line_range, llm_view(table, entry["title"], view["heading"])
                    assert body[start:end] == node[1]
                    assert inline.pop(node, 0) == 1
                    continue
                if _table_is_criterion(table) or _comparison_columns(table) is not None:
                    assert identity not in actual
                    continue
                record = actual.pop(identity)
                assert entry["class_no"] or entry["action"] == "annex"
                kind = "급여기준" if entry["class_no"] else "서식"
                assert record["kind"] == kind
                assert record["sequence"] == path.stem
                assert record["notice_number"] == notice["version"]["발령번호"]
                assert record["source_url"] == f"https://www.law.go.kr/LSW/admRulLsInfoP.do?admRulSeq={path.stem}"
                if kind == "급여기준":
                    title, shape, *facts = llm_view(table, entry["title"], view["heading"]).split("\n")
                    assert (record["title"], record["shape"], record["facts"]) == (
                        title.removeprefix("[표] "), shape.removeprefix("형태: "), facts,
                    )
                else:
                    assert (record["rows"], record["cols"]) == (table["rows"], table["cols"])
                    assert record["cells"] == [
                        {field: cell[field] for field in ("row", "col", "rowSpan", "colSpan", "isHeader", "text")}
                        for cell in sorted(table["cells"], key=lambda cell: (cell["row"], cell["col"]))
                    ]
                    assert "facts" not in record
                    facts = [_form_cell_fact(cell) for cell in record["cells"]]
                root, *children = table_path
                trace = f'표 {root["table_index"]}' + "".join(
                    f' → 셀 ({child["row"]}, {child["column"]})의 표 {child["table_index"]}' for child in children
                )
                section = (
                    f'### {record["title"]} ({kind})\n\n'
                    f'[고시 {record["notice_number"]}호]({record["source_url"]}) · 첨부 {record["attachment_ordinal"]} · {trace}\n\n'
                    + record["shape"] + "\n\n" + "".join(f"- {fact}\n" for fact in facts)
                )
                assert markdown.count(section) == 1
            assert not inline
        assert not actual


def test_multilevel_headers_and_literal_field_separators():
    from drug_criteria.parsing.table_grid import structure_table

    cells = [
        (0, 0, 1, 2, "평가", True),
        (1, 0, 1, 1, "항목", True),
        (1, 1, 1, 1, "기준", True),
        (2, 0, 1, 1, "X; 평가 > 기준: Y", False),
        (2, 1, 1, 1, "A：B\n①  항목\n② 하위", False),
    ]
    table = structure_table({"rows": 3, "cols": 2, "cellCount": len(cells), "cells": [
        dict(row=row, col=col, rowSpan=height, colSpan=width, text=text, isHeader=header)
        for row, col, height, width, text, header in cells
    ]})
    text = llm_view(table, "평가표")
    assert text.splitlines() == [
        "[표] 평가표",
        "형태: 목록표 (열: 평가 > 항목, 평가 > 기준)",
        "평가 > 항목: X; 평가 > 기준: Y; 평가 > 기준: A：B / ①  항목 / ② 하위",
    ]
    assert parse_llm_view(table, text, "평가표")[-1] == ["X; 평가 > 기준: Y", "A：B / ①  항목 / ② 하위"]
