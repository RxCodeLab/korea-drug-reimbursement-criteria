from copy import deepcopy

import pytest

import build_site
import documents
import ingest
import verify
from outline import entry_trees, walk_nodes
from tables import llm_view, parse_llm_view, table_grid, view_ranges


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
    assert '<th scope="colgroup" data-first rowspan="2" colspan="2">' in html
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
