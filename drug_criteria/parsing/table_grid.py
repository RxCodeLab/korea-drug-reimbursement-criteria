from __future__ import annotations

import re

from drug_criteria.contracts.table_records import _dehyphenate_cell_text, _joined_label, _matrix, table_grid


_RECORD_HEADERS = {
    ("환자군", "투여방법·기간"), ("환자군", "투여시작기준"), ("환자군", "투여중지기준"),
    ("연령", "최초투여량", "추가관리"), ("약제명", "관리기간", "비고"),
    ("투여시점연령", "운동기능평가도구주2"), ("지표", "기준"),
    ("성분군", "성분명"), ("신기능", "1회투여량"), ("몸무게", "1회투여량"),
    ("Item", "Score"),
}


def _marked_header_rows(grid, cells):
    for index, row in enumerate(grid):
        if not any(cell is not None and cells[cell]["isHeader"] for cell in row):
            return index
    return len(grid)


def _explicit_record_headers(grid, cells):
    for row_index, row in enumerate(grid[:-1]):
        unique = list(dict.fromkeys(row))
        labels = tuple(re.sub(r"\s+", "", cells[index]["text"]) for index in unique)
        if labels in _RECORD_HEADERS:
            return row_index + 1
        if len(unique) != 1 or not labels[0]:
            break
    return 0


def structure_table(table: dict, *, shared_header_rows: int | None = None) -> dict:
    cells = table.get("cells")
    if not isinstance(cells, list) or table.get("cellCount") != len(cells) or any(
        not isinstance(cell, dict) or not isinstance(cell.get("text"), str)
        or not isinstance(cell.get("isHeader"), bool) or not isinstance(cell.get("nested", []), list)
        for cell in cells
    ):
        return {**table, "fallback": "rhwp JSON 표의 셀 목록 또는 필드가 잘못되었습니다"}
    cells = [
        {**cell,
         "nested": [structure_table(child) for child in cell.get("nested", [])]}
        for cell in cells
    ]
    structured = {**table, "cells": cells}
    grid, errors = table_grid(structured)
    if not errors and (_table_is_criterion(structured) or _comparison_columns(structured) is not None):
        structured["layout"] = True
    header_rows = shared_header_rows
    if header_rows is None:
        header_rows = _marked_header_rows(grid, cells)
        if not header_rows and not errors:
            header_rows = _explicit_record_headers(grid, cells)
    corner = grid[0][0] if grid else None
    label_cols = cells[corner]["colSpan"] if corner is not None else 0
    values = [
        [_dehyphenate_cell_text(cells[index]["text"]) if index is not None else "" for index in row]
        for row in grid
    ]
    matrix = _matrix(values, header_rows, label_cols) if any(cell["isHeader"] for cell in cells) else {}
    shape = "matrix" if matrix else "key-value" if table["cols"] == 2 and not header_rows else "record"
    return {**structured, "header_rows": list(range(header_rows)), "shape": shape, **matrix,
            **({"grid_errors": errors} if errors else {})}


def _legacy_matrix(values: list[list[str]], headers: int) -> list[str]:
    if not 0 < headers < len(values):
        return []
    columns = [
        _joined_label([row[col] for row in values[:headers]]) for col in range(len(values[0]))
    ]
    lines = []
    all_marks = set()
    for row in values[headers:]:
        marks = [(col, value) for col, value in enumerate(row)
                 if 0 < len(value) <= 4 and not any(char.isdigit() for char in value)]
        mark_columns = {col for col, _ in marks}
        label = _joined_label([value for col, value in enumerate(row) if col not in mark_columns])
        if not label or not marks or any(not columns[col] for col, _ in marks):
            return []
        all_marks.update(value for _, value in marks)
        lines.extend(f"{label} + {columns[col]}: {value}" for col, value in marks)
    return lines if len(all_marks) <= 2 else []


def _render_table_grid(table: dict, *, legacy_labels: bool = False) -> str:
    if "shape" not in table and not table.get("fallback"):
        table = structure_table(table)
    if table.get("fallback"):
        return "[표]\n" + "\n".join(cell["text"] for cell in table.get("cells", [])
                                    if isinstance(cell, dict) and isinstance(cell.get("text"), str))
    cells = table["cells"]
    grid, _ = table_grid(table)
    if legacy_labels:
        values = [
            [_dehyphenate_cell_text(cells[index]["text"]) if index is not None else "" for index in row]
            for row in grid
        ]
        legacy = _legacy_matrix(values, _marked_header_rows(grid, cells))
        if legacy:
            return "[표]\n" + "\n".join(legacy)
    if table["shape"] == "matrix":
        return "[표]\n" + "\n".join(
            f"{pair['row_label']} + {pair['column_label']}: {pair['mark']}" for pair in table["pairs"]
        )
    rendered = []
    for row in grid:
        values = []
        for col, index in enumerate(row):
            if col and index == row[col - 1]:
                continue
            if index is None:
                values.append("")
                continue
            cell = cells[index]
            nested = cell.get("nested", [])
            value = _dehyphenate_cell_text(cell["text"])
            if nested and not legacy_labels and len(rendered) == cell["row"]:
                value = "\n".join([value, *(_render_table_grid(child) for child in nested)]).strip()
            values.append(value)
        rendered.append(" | ".join(values).rstrip(" |"))
    return "[표]\n" + "\n".join(line for line in rendered if line.strip(" |"))


def _comparison_columns(table: dict) -> set[int] | None:
    headers = [
        (cell["col"], re.sub(r"\s+", "", cell["text"]), cell["colSpan"])
        for cell in table["cells"] if cell["isHeader"]
    ]
    current = any(text.startswith("현행") for _, text, _ in headers)
    reason = any(text == "사유" for _, text, _ in headers)
    revision = next(((col, span) for col, text, span in headers if text.startswith("개정")), None)
    if not (current and reason and revision):
        return None
    column, width = revision
    selected = set(range(column, column + width))
    if width == 1:
        division = [col for col, text, _ in headers if text == "구분"]
        if division:
            selected.add(min(division))
    return selected


def _criterion_headings(table: dict) -> list[tuple[dict, dict]]:
    headings = [(cell, re.sub(r"\s+", "", cell["text"])) for cell in table["cells"]]
    divisions = [cell for cell, text in headings if text == "구분"]
    details = [cell for cell, text in headings if text.startswith("세부인정기준")]
    return [(division, detail) for division in divisions for detail in details
            if division["row"] < detail["row"] + detail["rowSpan"]
            and detail["row"] < division["row"] + division["rowSpan"]]


def _table_is_criterion(table: dict) -> bool:
    return bool(_criterion_headings(table))


def criterion_body_column(table: dict) -> bool:
    return any(detail["col"] == 1 for _, detail in _criterion_headings(table))
