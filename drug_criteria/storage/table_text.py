from __future__ import annotations

import re

from drug_criteria.contracts.table_records import TableStructureError, _dehyphenate_cell_text, _matrix, table_grid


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
