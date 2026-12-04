from __future__ import annotations

import re
import unicodedata
from collections import defaultdict
from copy import deepcopy

from drug_criteria.contracts.text_normalization import normalize_punctuation


class TableStructureError(ValueError):
    pass


_MATRIX_MARKS = frozenset({"인정", "불인정", "○", "◯", "×", "O", "X", "✓", "●", "△", "-"})
_HYPHEN_LINEBREAK = re.compile(r"([A-Za-z])-\s*\n\s*(?=[a-z])")


def _joined_label(parts: list[str]) -> str:
    unique: list[str] = []
    for part in parts:
        if part and (not unique or unique[-1] != part):
            unique.append(part)
    return " ".join(unique)


def _dehyphenate_cell_text(text: str) -> str:
    return re.sub(r"\s+", " ", _HYPHEN_LINEBREAK.sub(r"\1", text)).strip()


def table_grid(table: dict) -> tuple[list[list[int | None]], list[str]]:
    rows, cols = table.get("rows"), table.get("cols")
    if type(rows) is not int or type(cols) is not int or min(rows, cols) < 1 or rows * cols > 1_000_000:
        return [], ["표의 행·열 수가 잘못되었습니다"]
    grid = [[None for _ in range(cols)] for _ in range(rows)]
    errors = []
    for index, cell in enumerate(table["cells"]):
        row, col, height, width = (cell.get(key) for key in ("row", "col", "rowSpan", "colSpan"))
        if (any(type(value) is not int for value in (row, col, height, width))
                or min(row, col) < 0 or min(height, width) < 1
                or row + height > rows or col + width > cols):
            errors.append(f"표 셀 좌표 또는 병합 범위가 잘못되었습니다 ({row}, {col})")
            continue
        for y in range(row, row + height):
            for x in range(col, col + width):
                if grid[y][x] is not None:
                    errors.append(f"표 셀 병합이 겹칩니다 ({y}, {x})")
                else:
                    grid[y][x] = index
    missing = sum(index is None for row in grid for index in row)
    if missing:
        errors.append(f"병합 후 표 격자에 비어 있는 좌표가 {missing}개 있습니다")
    return grid, errors


def _repair_labels(rows: list[str], columns: list[str]) -> tuple[list[str], list[str]]:
    def repair(label: str, opposite: list[str]) -> str:
        if label in opposite:
            return label
        compact = re.sub(r"\s+", "", label).casefold()
        matches = {other for other in opposite if re.sub(r"\s+", "", other).casefold() == compact}
        if len(matches) == 1:
            other = matches.pop()
            return min((label, other), key=lambda value: (value.count(" "), value.casefold(), value))
        return label

    return [repair(label, columns) for label in rows], [repair(label, rows) for label in columns]


def _matrix(grid: list[list[str]], headers: int, label_cols: int) -> dict:
    if not 0 < headers < len(grid) or not 0 < label_cols < len(grid[0]):
        return {}
    values = [row[label_cols:] for row in grid[headers:]]
    marks = {mark for row in values for mark in row if mark}
    if not marks <= _MATRIX_MARKS:
        return {}
    rows = [_joined_label(row[:label_cols]) for row in grid[headers:]]
    columns = [
        _joined_label([grid[row][col] for row in range(headers)])
        for col in range(label_cols, len(grid[0]))
    ]
    rows, columns = _repair_labels(rows, columns)
    if not marks and (len(rows) < 2 or len(rows) != len(columns) or set(rows) != set(columns) or "" in rows):
        return {}
    pairs = [
        {"row_label": row_label, "column_label": column_label, "mark": mark}
        for row_label, row in zip(rows, values, strict=True)
        for column_label, mark in zip(columns, row, strict=True)
        if mark
    ]
    return {"row_labels": rows, "column_labels": columns, "pairs": pairs}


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


def _nested_anchor(item: dict) -> int | None:
    path = item.get("containerPath")
    if isinstance(path, list) and path and isinstance(path[-1], dict):
        anchor = path[-1].get("paragraph")
        if not isinstance(anchor, bool) and isinstance(anchor, int) and anchor >= 0:
            return anchor
    return None


def _nested_cell_lines(
    text: str, nested: list[dict], *, legacy_labels: bool = False, cell_lines: list[bool] | None = None,
) -> list[str]:
    paragraphs = text.split("\n")
    anchored: dict[int, list[str]] = {}
    pending: list[str] = []
    for item in nested:
        rendered = _render_table_grid(item, legacy_labels=legacy_labels)
        anchor = _nested_anchor(item)
        if anchor is not None and anchor < len(paragraphs):
            anchored.setdefault(anchor, []).append(rendered)
        else:
            pending.append(rendered)
    pieces = []
    if anchored:
        for index, paragraph in enumerate(paragraphs):
            tables = anchored.get(index, ())
            if not tables or paragraph.strip():
                pieces.append((paragraph, True))
            pieces.extend((table, False) for table in tables)
    else:
        pieces.append((text, True))
    raw_body = "\n".join(piece for piece, _ in pieces)
    body = raw_body.strip()
    segments = [line for line in [body, *pending] if line]
    if cell_lines is not None:
        if body:
            first = raw_body[:len(raw_body) - len(raw_body.lstrip())].count("\n")
            flags = [origin for piece, origin in pieces for _ in range(piece.count("\n") + 1)]
            cell_lines.extend(flags[first:first + body.count("\n") + 1])
        cell_lines.extend(False for item in pending if item for _ in range(item.count("\n") + 1))
    return segments


def _table_lines(
    table: object, *, legacy_labels: bool = False, criterion_rows: list[tuple[int, int, int]] | None = None,
    line_cells: list[tuple[int, int] | None] | None = None,
    cell_lines: dict[tuple[int, int], tuple[int, int]] | None = None,
) -> list[str]:
    if not isinstance(table, dict):
        raise TableStructureError("rhwp JSON 표 항목이 잘못되었습니다")
    rows = table.get("rows")
    cols = table.get("cols")
    cells = table.get("cells")
    cell_count = table.get("cellCount")
    if (isinstance(rows, bool) or not isinstance(rows, int) or rows < 0
            or isinstance(cols, bool) or not isinstance(cols, int) or cols < 0
            or not isinstance(cells, list) or cell_count != len(cells)):
        raise TableStructureError("rhwp JSON 표 구조가 잘못되었습니다")
    grouped: dict[int, list[tuple[int, bool, str, int, list[dict]]]] = {}
    seen: set[tuple[int, int]] = set()
    for cell in cells:
        if not isinstance(cell, dict):
            raise TableStructureError("rhwp JSON 표 셀이 잘못되었습니다")
        row, column, text, is_header = cell.get("row"), cell.get("col"), cell.get("text"), cell.get("isHeader")
        row_span, col_span = cell.get("rowSpan"), cell.get("colSpan")
        if (isinstance(row, bool) or not isinstance(row, int) or not 0 <= row < rows
                or isinstance(column, bool) or not isinstance(column, int) or not 0 <= column < cols
                or isinstance(row_span, bool) or not isinstance(row_span, int) or row_span < 1
                or isinstance(col_span, bool) or not isinstance(col_span, int) or col_span < 1
                or not isinstance(is_header, bool) or not isinstance(text, str)
                or (row, column) in seen):
            raise TableStructureError("rhwp JSON 표 셀 필드가 잘못되었습니다")
        seen.add((row, column))
        nested = cell.get("nested", [])
        if not isinstance(nested, list) or not all(isinstance(item, dict) for item in nested):
            raise TableStructureError("rhwp JSON 중첩 표 구조가 잘못되었습니다")
        grouped.setdefault(row, []).append((column, is_header, text, col_span, nested))

    selected_columns = _comparison_columns(table)

    lines: list[str] = []
    position = 0
    for row, row_cells in sorted(grouped.items()):
        if all(is_header for _, is_header, _, _, _ in row_cells):
            continue
        start = position
        body_start = None
        for column, _, text, col_span, nested in sorted(row_cells):
            if selected_columns is not None and (column not in selected_columns or col_span == cols):
                continue
            if text.strip() or nested:
                if column == 1 and cols == 2:
                    body_start = position
                flags = [] if line_cells is not None else None
                segments = _nested_cell_lines(text, nested, legacy_labels=legacy_labels, cell_lines=flags)
                lines.extend(segments)
                if line_cells is not None:
                    line_cells.extend((row, column) if flag else None for flag in flags)
                cell_start = position
                position += sum(segment.count("\n") + 1 for segment in segments)
                if cell_lines is not None:
                    cell_lines[row, column] = cell_start, position
        if criterion_rows is not None and body_start is not None and start < body_start < position:
            criterion_rows.append((start, body_start, position))
    return lines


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


_ROW_CLASS = re.compile(r"^\s*\[\s*(\d{3}|일반\s*원칙)\s*\]")
_ROW_BODY_START = re.compile(r"^(?:\d+[.)]|허가사항|식품의약품안전처장|각\s*약제|동\s*약제|약값|아래와|[○※●□■-])")
_ROW_DOSAGE_TITLE = re.compile(r"^[A-Za-z가-힣][^\n]{0,100}?(?:경구제|주사제|흡입제|외용제|패취제|제제)(?:\s*\(|\s*$)")


def _row_title_key(text: str) -> str:
    return "".join(char for char in unicodedata.normalize("NFKC", text).casefold() if char.isalnum())


def criterion_row_owners(
    table: dict, entries: list[dict | None], local: range = range(0),
    cell_titles: dict[tuple[int, int], tuple[int, int]] | None = None,
) -> dict[int, int | None]:
    if not table.get("layout") or table.get("fallback") or table.get("grid_errors"):
        return {}
    divisions = {division["col"] for division, _ in _criterion_headings(table)}
    revised = set()
    if _comparison_columns(table) is not None:
        for cell in table["cells"]:
            if not cell["isHeader"]:
                continue
            heading = re.sub(r"\s+", "", cell["text"])
            if heading == "구분":
                divisions.add(cell["col"])
            elif heading.startswith("개정"):
                revised.update(range(cell["col"], cell["col"] + cell["colSpan"]))
    titles = defaultdict(set)
    for index, entry in enumerate(entries):
        if not entry or not entry.get("class_no"):
            continue
        for title in (entry["title"], entry.get("matching_title", "")):
            key = _row_title_key(title)
            if len(key) >= 3:
                titles[key].add(index)

    title_columns = divisions | revised
    division_matches = defaultdict(set)
    revision_matches = defaultdict(set)
    trailing_candidates = {}
    trailing = set(criterion_footer_rows(table, {}))
    for cell in table["cells"]:
        column = cell["col"]
        full_width = cell["colSpan"] == table["cols"]
        if cell["isHeader"] or (column not in title_columns and not full_width):
            continue
        candidate = normalize_punctuation(cell["text"]).strip()
        cell_title = (cell_titles or {}).get((cell["row"], column))
        class_no = _ROW_CLASS.match(candidate)
        in_division = column in divisions
        if cell_title and not in_division:
            candidate = "\n".join(candidate.splitlines()[:cell_title[1]])
        if class_no:
            candidate = candidate[class_no.end():]
        lines = [line.strip() for line in candidate.splitlines() if line.strip()]
        prefixes = [candidate] if lines and in_division and not full_width else []
        if not prefixes:
            for line in lines[:8]:
                if _ROW_BODY_START.match(line) or _ROW_CLASS.match(line):
                    break
                prefixes.append(f"{prefixes[-1]} {line}" if prefixes else line)
        owners = set()
        for prefix in reversed(prefixes):
            key = _row_title_key(prefix)
            matched = titles.get(key, set())
            if not matched:
                name, product, _ = key.partition("품명")
                if product and len(name) >= 6:
                    matched = titles.get(name, set())
            if class_no:
                number = _row_title_key(class_no[1])
                matched = {index for index in matched if entries[index]["class_no"] == number}
            if matched:
                owners = {cell_title[0]} if cell_title and cell_title[0] in matched else (
                    matched.intersection(local) or matched
                )
                break
        matches = division_matches if in_division else revision_matches
        row = cell["row"]
        resembles_title = bool((class_no or cell_title) and prefixes) or any(
            _ROW_DOSAGE_TITLE.match(prefix) for prefix in prefixes
        )
        if not owners and row in trailing:
            number = _row_title_key(class_no[1]) if class_no else ""
            trailing_candidates[row] = number, resembles_title, matches
        elif owners or resembles_title:
            matches[row].update(owners)

    criterion_classes = {entries[owner]["class_no"]
                         for matches in (division_matches, revision_matches)
                         for owners in matches.values() for owner in owners}
    last_criterion = max((*division_matches, *revision_matches), default=-1)
    for row, (class_no, resembles_title, matches) in trailing_candidates.items():
        if class_no in criterion_classes or (row < last_criterion and resembles_title):
            matches.setdefault(row, set())

    matches = {**revision_matches, **division_matches}
    footer = criterion_footer_rows(table, matches)
    rows = {}
    owner = None
    for row in range(min(matches, default=table["rows"]), table["rows"] - len(footer)):
        if row in matches:
            candidates = matches[row]
            owner = next(iter(candidates)) if len(candidates) == 1 else None
        rows[row] = owner
    return rows


def criterion_footer_rows(table: dict, row_owners: dict) -> list[int]:
    full_width = {cell["row"] for cell in table["cells"]
                  if cell["colSpan"] == table["cols"] and cell["rowSpan"] == 1}
    start = table["rows"]
    last_criterion = max(row_owners, default=-1)
    while start - 1 > last_criterion and start - 1 in full_width:
        start -= 1
    return list(range(start, table["rows"]))


_BLANK = "(빈칸)"
_LINE_BREAK = re.compile(r"\r\n|\r|\n")
_LIST_ITEM = re.compile(r"^\s*(?:[○●□■ㆍ·•※*\-]|[①-⑳㉮-㉻]|\(?[0-9가-하]+[.)](?=\s))")


def fact_text(text: str) -> str:
    lines = _LINE_BREAK.split(text)
    separator = " / " if sum(bool(_LIST_ITEM.match(line)) for line in lines) >= 2 else " "
    return separator.join(lines)


def _view_grid(table: dict) -> tuple[list[list[str]], list[str], list[str], int, int, str]:
    grid, errors = table_grid(table)
    if errors:
        raise TableStructureError(errors[0])
    cells = table["cells"]
    values = [[fact_text(cells[index]["text"]) for index in row] for row in grid]
    header_count = len(table["header_rows"])
    label_columns = 0
    rows = []
    columns = []
    if table["shape"] == "matrix":
        rows, columns = table["row_labels"], table["column_labels"]
        label_columns = table["cols"] - len(columns)
        if len(rows) != table["rows"] - header_count or label_columns < 1 or not columns:
            raise TableStructureError("교차표 라벨 개수가 격자와 다릅니다")
        shape = "교차표 (행 약제 × 열 약제 → 표시), 빈칸은 표시 없음"
        for index, label in enumerate(rows, header_count):
            values[index][:label_columns] = [label] * label_columns
        for row in values[:header_count]:
            row[label_columns:] = columns
    elif table["shape"] == "key-value":
        shape = "항목표"
    else:
        for col in range(table["cols"]):
            ancestors = list(dict.fromkeys(row[col] for row in grid[:header_count]))
            header = " > ".join(fact_text(cells[index]["text"]) for index in ancestors if cells[index]["text"])
            columns.append(header or f"열 {col + 1}")
        shape = f"목록표 (열: {', '.join(columns)})"
    return values, rows, columns, header_count, label_columns, f"형태: {shape}"


def llm_view(table: dict, title: str, heading: str = "") -> str:
    values, rows, columns, headers, labels, shape = _view_grid(table)
    lines = ["[표] " + (f"{title} · {heading}" if heading else title), shape]
    if table["shape"] == "matrix":
        lines.extend(f"{row_label} + {column_label}: {value or _BLANK}"
                     for row_label, row in zip(rows, values[headers:], strict=True)
                     for column_label, value in zip(columns, row[labels:], strict=True))
    elif table["shape"] == "key-value":
        lines.extend(f"{key}: {value}" for key, value in values)
    else:
        lines.extend("; ".join(f"{header}: {value}" for header, value in zip(columns, row, strict=True))
                     for row in values[headers:])
    return "\n".join(lines)


def parse_llm_view(table: dict, text: str, title: str, heading: str = "") -> list[list[str]]:
    template, rows, columns, headers, labels, shape = _view_grid(table)
    lines = text.split("\n")
    if len(lines) < 2:
        raise TableStructureError("표 제목·형태 줄이 누락되었습니다")
    header, shape_line, *facts = lines
    expected_header = "[표] " + (f"{title} · {heading}" if heading else title)
    if header != expected_header or shape_line != shape:
        raise TableStructureError("표 제목·제목 경로 또는 형태가 저장 구조와 다릅니다")

    def remove_prefix(line: str, prefix: str) -> str:
        if not line.startswith(prefix):
            raise TableStructureError(f"표 사실의 라벨 또는 구분 기호가 다릅니다 ({prefix.strip()})")
        return line[len(prefix):]

    grid = [row.copy() for row in template[:headers]]
    if table["shape"] == "matrix":
        if len(facts) != len(rows) * len(columns):
            raise TableStructureError("교차표 사실 줄 수가 격자와 다릅니다")
        for index, row_label in enumerate(rows):
            start = index * len(columns)
            marks = [remove_prefix(line, f"{row_label} + {column}: ")
                     for column, line in zip(columns, facts[start:start + len(columns)], strict=True)]
            grid.append([row_label] * labels + ["" if mark == _BLANK else mark for mark in marks])
    elif table["shape"] == "key-value":
        for line, (key, _) in zip(facts, template, strict=True):
            grid.append([line[:len(key)], remove_prefix(line, f"{key}: ")])
    else:
        for line, expected in zip(facts, template[headers:], strict=True):
            row = []
            line = remove_prefix(line, f"{columns[0]}: ")
            for next_column, expected_value in zip(columns[1:], expected[:-1], strict=True):
                delimiter = f"; {next_column}: "
                position = line.find(delimiter)
                if position >= 0 and line.find(delimiter, position + 1) >= 0:
                    position = len(expected_value)
                if position < 0:
                    raise TableStructureError(f"표 사실에서 다음 열을 찾지 못했습니다 ({next_column})")
                row.append(line[:position])
                line = remove_prefix(line[position:], delimiter)
            row.append(line)
            grid.append(row)
    return grid


def round_trip_error(table: dict, text: str, title: str, heading: str) -> str | None:
    try:
        if table["shape"] == "matrix":
            indices, errors = table_grid(table)
            if errors:
                raise TableStructureError(errors[0])
            cells = table["cells"]
            raw = [[_dehyphenate_cell_text(cells[index]["text"]) for index in row] for row in indices]
            dimensions = len(table["header_rows"]), table["cols"] - len(table["column_labels"])
            canonical = _matrix(raw, *dimensions)
            if any(table[key] != canonical.get(key) for key in ("row_labels", "column_labels", "pairs")):
                return "LLM 표 왕복 검증 실패 (원본 교차표 라벨 또는 표시가 저장 조합과 다릅니다)"
        actual = parse_llm_view(table, text, title, heading)
        expected = _view_grid(table)[0]
        for y, (expected_row, actual_row) in enumerate(zip(expected, actual, strict=True)):
            for x, (wanted, found) in enumerate(zip(expected_row, actual_row, strict=True)):
                if wanted != found:
                    return f"LLM 표 왕복 검증 셀 불일치 ({y}, {x})"
    except ValueError as exc:
        return f"LLM 표 왕복 검증 실패 ({exc})"
    return None


def walk_tables(tables):
    for table, _ in tables_with_paths(tables):
        yield table


def tables_with_paths(tables, parent_path=(), parent_cell=None):
    for table in tables:
        position = {"table_index": table["index"]}
        if parent_cell is not None:
            position.update(row=parent_cell.get("source_row", parent_cell["row"]), column=parent_cell["col"])
        path = (*parent_path, position)
        yield table, path
        if not table.get("fallback"):
            for cell in sorted(table["cells"], key=lambda cell: (cell["row"], cell["col"])):
                yield from tables_with_paths(cell.get("nested", ()), path, cell)


def matrix_tables(table):
    return (child for child in walk_tables([table]) if child.get("shape") == "matrix")


def compact_span(body: str, text: str, *, omit_hyphens: bool = False) -> tuple[int, int] | None:
    def keep(char):
        return not char.isspace() and (not omit_hyphens or char != "-")

    offsets = [offset for offset, char in enumerate(body) if keep(char)]
    compact = "".join(body[offset] for offset in offsets)
    target = "".join(char for char in text if keep(char))
    start = compact.find(target)
    if not target or start < 0 or compact.find(target, start + 1) >= 0:
        return None
    return offsets[start], offsets[start + len(target) - 1] + 1


def _flat_source(table: dict, *, skip_corner: bool = False) -> str:
    cells = sorted(table["cells"], key=lambda cell: (cell["row"], cell["col"]))
    if skip_corner and re.sub(r"\s+", "", cells[0]["text"]) == "구분":
        cells = cells[1:]
    return "\n".join(cell["text"] for cell in cells)


def replace_flat_matrix(body: str, table: dict) -> str | None:
    span = compact_span(body, _flat_source(table, skip_corner=True), omit_hyphens=True)
    if span is None:
        return None
    start, end = span
    return body[:start] + _render_table_grid(table) + body[end:]


def _repeated_row_span(body: str, table: dict) -> tuple[int, int] | None:
    rows = {}
    for cell in sorted(table["cells"], key=lambda cell: (cell["row"], cell["col"])):
        rows.setdefault(cell["row"], []).append(cell["text"])
    compact = [re.sub(r"\s+", "", normalize_punctuation("".join(row))) for row in rows.values()]
    if len(compact) < 2 or not all(compact):
        return None
    pattern = "".join(f"(?:{re.escape(row)})+" for row in compact)
    offsets = [offset for offset, char in enumerate(body) if not char.isspace()]
    matches = list(re.finditer(pattern, "".join(body[offset] for offset in offsets)))
    if len(matches) == 1:
        match = matches[0]
        return offsets[match.start()], offsets[match.end() - 1] + 1
    return None


def _table_span(body: str, table: dict) -> tuple[int, int] | None:
    if table.get("layout"):
        return None
    candidates = [_render_table_grid(table), _render_table_grid(table, legacy_labels=True), _flat_source(table)]
    spans = (compact_span(body, normalize_punctuation(candidate))
             for candidate in dict.fromkeys(candidates) if candidate.strip() not in ("", "[표]"))
    for start, end in [span for span in spans if span] + [_repeated_row_span(body, table) or (-1, -1)]:
        if start < 0:
            continue
        line_start = body.rfind("\n", 0, start) + 1
        suffix = body[end:].partition("\n")[0]
        if not body[line_start:start].strip() and not suffix.strip():
            return line_start, end + len(suffix)
    return None


def _placements(tables, headings, parent_heading=""):
    for table in tables:
        if table.get("fallback"):
            continue
        yield table, parent_heading
        for cell in sorted(table["cells"], key=lambda cell: (cell["row"], cell["col"])):
            lines = cell["text"].split("\n")
            for child in cell.get("nested", ()):
                anchor = _nested_anchor(child)
                heading = headings("\n".join(lines[:anchor + 1])) if anchor is not None else ""
                yield from _placements([child], headings, heading or parent_heading)


def resolve_entry_views(body, tables, headings):
    tables = deepcopy(tables)
    placed = []
    for table, heading in _placements(tables, headings):
        table.pop("view", None)
        if table.get("grid_errors"):
            continue
        span = _table_span(body, table)
        if span is None or any(span[0] < end and start < span[1] for start, end, *_ in placed):
            table["view"] = {"heading": heading, "inline": False}
            continue
        start, end = span
        path = headings(body[:start]) or heading
        placed.append((start, end, table, path))

    return tables, sorted(placed)


def entry_views(body: str, title: str, tables: list[dict], headings, *, paths=None, resolved=None) -> tuple[str, list[dict]]:
    tables, placed = resolved if resolved is not None else resolve_entry_views(body, tables, headings)
    paths = paths or {}
    pieces = []
    offset = 0
    length = 0
    for start, end, table, heading in placed:
        heading = paths.get(table["index"], heading)
        before = body[offset:start]
        pieces.append(before)
        length += len(before)
        text = llm_view(table, title, heading)
        table["view"] = {"start": length, "end": length + len(text), "heading": heading, "inline": True,
                         "source_start": start, "source_end": end}
        pieces.append(text)
        length += len(text)
        offset = end
    pieces.append(body[offset:])
    return "".join(pieces), tables


def view_ranges(tables):
    return sorted((table for table in walk_tables(tables) if table.get("view", {}).get("inline")),
                  key=lambda table: table["view"]["start"])


def human_view(table: dict, title: str) -> dict:
    headers = len(table["header_rows"])
    matrix = table["shape"] == "matrix"
    label_columns = table["cols"] - len(table["column_labels"]) if matrix else 1
    rows = [[] for _ in range(table["rows"])]
    cells = sorted(table["cells"], key=lambda cell: (cell["row"], cell["col"]))
    column_headers = [(i, cell) for i, cell in enumerate(cells) if cell["row"] < headers]
    row_headers = [(i, cell) for i, cell in enumerate(cells)
                   if cell["row"] >= headers and cell["col"] < label_columns
                   and (matrix or table["shape"] == "key-value")]
    explicit_headers = (headers > 1 or any(cell["colSpan"] > 1 for _, cell in column_headers)
                        or any(cell["rowSpan"] > 1 for _, cell in row_headers))
    for index, cell in enumerate(cells):
        row, col = cell["row"], cell["col"]
        scope = ""
        if row < headers:
            scope = "colgroup" if cell["colSpan"] > 1 else "col"
        elif (matrix or table["shape"] == "key-value") and col < label_columns:
            scope = "rowgroup" if cell["rowSpan"] > 1 else "row"
        rendered = {
            "text": cell["text"], "rowSpan": cell["rowSpan"], "colSpan": cell["colSpan"],
            "scope": scope, "first": col == 0,
            "check": matrix and row >= headers and col >= label_columns
            and _dehyphenate_cell_text(cell["text"]) in {"인정", "○", "◯", "O", "✓", "●"},
        }
        if scope:
            rendered["header_id"] = index
        elif explicit_headers:
            rendered["headers"] = [
                i for i, header in column_headers
                if header["col"] < col + cell["colSpan"] and col < header["col"] + header["colSpan"]
            ] + [
                i for i, header in row_headers
                if header["col"] < col and header["row"] < row + cell["rowSpan"]
                and row < header["row"] + header["rowSpan"]
            ]
        rows[row].append(rendered)
    view = table["view"]
    return {"caption": view["heading"] or title, "headers": headers, "rows": rows}


def body_views(body: str, tables, title: str):
    parts = []
    offset = 0
    for table in view_ranges(tables):
        start, end = table["view"]["start"], table["view"]["end"]
        view = human_view(table, title)
        view["text"] = body[start:end]
        parts.extend((body[offset:start], view))
        offset = end
    parts.append(body[offset:])
    return parts


def browser_table_views(body: str, tables, title: str):
    views = []
    offset = units = 0
    scopes = ("", "col", "row", "colgroup", "rowgroup")
    for table in view_ranges(tables):
        start, end = table["view"]["source_start"], table["view"]["source_end"]
        if end > len(body):
            break
        units += len(body[offset:start].encode("utf-16-le")) // 2
        browser_start = units
        view = human_view(table, title)
        units += len(body[start:end].encode("utf-16-le")) // 2
        rows = [
            [[cell["text"], cell["rowSpan"], cell["colSpan"],
              scopes.index(cell["scope"]) | (8 if cell["first"] else 0) | (16 if cell["check"] else 0),
              *([cell["headers"]] if cell.get("headers") else ())]
             for cell in row] for row in view["rows"]
        ]
        views.append([browser_start, units, view["caption"], view["headers"], rows])
        offset = end
    return views


def cells_in_prose(table: dict, compact_prose: str) -> bool:
    cells = [re.sub(r"\s+", "", normalize_punctuation(cell["text"]))
             for cell in table["cells"] if cell["text"].strip()]
    return bool(cells) and all(cell in compact_prose for cell in cells)
