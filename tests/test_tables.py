import json
import re
import subprocess
from collections import Counter
from copy import deepcopy
from pathlib import Path

import pytest

import build_site
import documents
import ingest
import verify
from outline import entry_trees, render_text, walk_nodes
from outline_export import export
from tables import llm_view, parse_llm_view, table_grid, tables_with_paths, view_ranges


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
    html, _ = build_site.criterion_body_html(criterion, False, "revision-1")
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
    html, _ = build_site.criterion_body_html(entry, False, "revision-1")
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
    html, _ = build_site.criterion_body_html(entry, False, "revision-1")
    assert '<details class="table-source"><summary>고시 원문 표</summary>' in html
    row = next(row for row in build_site.build_index([notice]) if row["key"] == entry["block_identity"])
    assert len(row["table_views"]) == len(view_ranges(entry["tables"]))
    assert "[표] " + entry["title"] not in row["body"]
    entry["body"] += "\n\n" + facts
    assert any("같은 셀 내용" in error for error in verify.table_errors(notice))


def test_browser_search_recovers_all_pre_b8_phrases():
    fixture = Path(__file__).parent / "fixtures/b8-search-phrases.json"
    rows = build_site.build_index(build_site.load_normalized())
    browser_rows = [
        build_site.browser_record(row, build_site.CRITERIA_INDEX_FIELDS if row["class_no"]
                                  else build_site.DOCUMENT_INDEX_FIELDS)
        for row in rows
    ]
    subprocess.run(["node", "-e", """
const assert = require('node:assert/strict');
const fs = require('node:fs');
const {searchableCriterion, searchTerms} = require(process.argv[1]);
const fixture = JSON.parse(fs.readFileSync(process.argv[2], 'utf8'));
const rows = JSON.parse(fs.readFileSync(0, 'utf8')).map(searchableCriterion);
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
""", str(build_site.ASSETS / "search-core.js"), str(fixture)],
                   input=json.dumps(browser_rows, ensure_ascii=False).encode("utf-8"), check=True)


@pytest.mark.parametrize("edit", ["both_bodies", "inside_source_range", "all_table_fields"])
def test_publication_rejects_table_source_tampering(parsed_notice, tmp_path, monkeypatch, edit):
    notice = deepcopy(parsed_notice("2026-242"))
    sequence = notice["version"]["행정규칙일련번호"]
    raw = tmp_path / "raw"
    raw.mkdir()
    source = next(ingest.RAW.glob("*_2026-242/meta.json")).parent
    (raw / source.name).symlink_to(source, target_is_directory=True)
    normalized = tmp_path / "normalized"
    normalized.mkdir()
    (tmp_path / "versions.json").write_text(json.dumps([notice["version"]]), encoding="utf-8")
    monkeypatch.setattr(verify, "RAW", raw)
    monkeypatch.setattr(verify, "NORMALIZED", normalized)
    monkeypatch.setattr(verify, "DATA", tmp_path)
    monkeypatch.setattr(verify, "validate_mfds_items", lambda: [])
    monkeypatch.setattr(verify, "_published_hira_rows", lambda *_: ([], []))
    monkeypatch.setattr(verify, "validate_class_names", lambda *_: [])
    monkeypatch.setattr(ingest, "DB_PATH", tmp_path / "criteria.db")
    monkeypatch.setattr(verify, "DB_PATH", ingest.DB_PATH)

    def publish_errors():
        (normalized / f"{sequence}.json").write_text(json.dumps(notice), encoding="utf-8")
        ingest._rebuild_database([notice])
        return verify.validate()

    assert publish_errors() == []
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
    assert any("첨부에서 다시 파싱한 표 항목" in error for error in publish_errors())


@pytest.mark.parametrize("number", ["2022-160", "2022-312", "2024-55"])
def test_annex_labels_the_form_also_printed_in_prose(parsed_notice, number):
    notice = parsed_notice(number)
    entry = next(entry for entry in notice["entries"] if entry["title"].startswith("[별지 3]"))
    html, _ = build_site.criterion_body_html(entry, False, "revision-1")
    repeated = r'<div class="notice-table"[^>]*><p class="table-overlap">본문에도 같은 서식이 있습니다\.</p>'
    assert re.search(repeated + r'(?:(?!</table>).)*사전심사\s*결과', html, re.DOTALL)
    assert html.count("비밀보장과 정보교환") >= 2


def test_outline_exports_non_inline_criterion_facts_with_nested_cell_path(parsed_notice, tmp_path):
    notice = parsed_notice("2024-186")
    sequence = notice["version"]["행정규칙일련번호"]
    normalized = tmp_path / "normalized"
    normalized.mkdir()
    (normalized / f"{sequence}.json").write_text(json.dumps(notice), encoding="utf-8")
    output = tmp_path / "outline"
    export(normalized, output)
    exported = json.loads((output / f"{sequence}.json").read_text())
    [record] = [record for record in exported["table_facts"] if "Item: Well; Score: 0" in record["facts"]]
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


def test_outline_accounts_for_every_unplaced_criterion_and_form_table(tmp_path):
    normalized = ingest.DATA / "normalized"
    output = tmp_path / "outline"
    export(normalized, output)
    records_by_notice = {
        path.stem: json.loads(path.read_text())["table_facts"]
        for path in output.glob("*.json")
    }
    assert sum(map(len, records_by_notice.values())) == 61
    counts = Counter()

    def key(ordinal, digest, block, row, path):
        return ordinal, digest, block, row, json.dumps(list(path), sort_keys=True)

    for path in sorted(normalized.glob("*.json")):
        notice = json.loads(path.read_text())
        records = records_by_notice[path.stem]
        markdown = (output / f"{path.stem}.md").read_text()
        actual = {key(record["attachment_ordinal"], record["attachment_sha256"], record["block_identity"],
                      record["row_ordinal"], record["table_path"]): record for record in records}
        assert len(actual) == len(records)
        for entry in notice["entries"]:
            for table, table_path in tables_with_paths(entry.get("tables", ())):
                if table["view"]["inline"]:
                    continue
                identity = key(entry["attachment_ordinal"], entry["attachment_sha256"], entry["block_identity"],
                               entry.get("row_ordinal", 1), table_path)
                if table.get("layout"):
                    counts["layout_or_comparison"] += 1
                    assert identity not in actual
                    continue
                record = actual.pop(identity)
                kind = "급여기준" if entry["class_no"] else "서식"
                counts[kind] += 1
                counts["nested_forms"] += kind == "서식" and len(table_path) > 1
                assert record["kind"] == kind
                assert record["sequence"] == path.stem
                assert record["notice_number"] == notice["version"]["발령번호"]
                assert record["source_url"] == f"https://www.law.go.kr/LSW/admRulLsInfoP.do?admRulSeq={path.stem}"
                assert record["source_url"] in markdown
                assert f'### {record["title"]} ({kind})' in markdown
                title, shape, *facts = llm_view(table, entry["title"], table["view"]["heading"]).splitlines()
                assert (record["title"], record["shape"], record["facts"]) == (
                    title.removeprefix("[표] "), shape.removeprefix("형태: "), facts,
                )
        assert not actual
    assert counts["급여기준"] == 22
    assert counts["서식"] == 39
    assert counts["nested_forms"] > 0
    assert counts["layout_or_comparison"] == 791


def test_multilevel_headers_and_literal_field_separators():
    from tables import structure_table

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
