from copy import deepcopy

import pytest

import documents
import ingest
import verify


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
    section = criterion["body"].split("(3) 인정 가능 2제 요법")[1].split("(4)")[0]
    assert section.count(": 인정") == len(EXPECTED_PAIRS)
    if number != "2026-117":
        assert "Metformin + SGLT-2 inhibitor dapagliflozin: 인정" in section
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
    assert not documents.table_grid(table)[1]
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
