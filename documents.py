from __future__ import annotations

import json
import os
import re
import subprocess
import tempfile
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from pathlib import Path
from zipfile import BadZipFile, ZipFile

# 환경 문제(pypdf 미설치)는 문서 오류로 위장되지 않고 import 시점에 그대로 터져야 한다.
from pypdf import PdfReader

PARSER_VERSION = "documents-24-notice-rows-rhwp-0.8.4"
_MAX_RHWP_OUTPUT = 128 * 1024 * 1024
_MAX_STDERR = 8 * 1024
_HEADER = re.compile(r"^\[(?:\d{3}|일반원칙)\](?:\s+\S.*)?$")
_ACTION = re.compile(r"\[\s*(신\s*설|변\s*경|삭\s*제)\s*\]")
# 고시 원문은 같은 구분 기호를 전각·유사 문자로 섮어 쓴다(예: `(품명∶`, `[222］`).
# 구조 파싱은 이 표로 정규화한 텍스트만 다룬다. NFKC는 ∶(U+2236)를 바꾸지 않고
# 본문의 로마숫자·단위 기호까지 바꾸므로 쓰지 않는다.
_PUNCTUATION_MAP = str.maketrans({
    "∶": ":", "：": ":",
    "［": "[", "］": "]",
    "（": "(", "）": ")",
})


def normalize_punctuation(text: str) -> str:
    """전각·유사 구분 기호를 ASCII로 맞춘다. 항목 경계 판정은 이 결과만 본다."""
    return text.translate(_PUNCTUATION_MAP)


def _is_class_header(line: str) -> bool:
    return _HEADER.fullmatch(normalize_punctuation(line.strip())) is not None


class ExtractionError(RuntimeError):
    pass


def _bounded_stderr(stderr: bytes | str | None) -> str:
    if isinstance(stderr, bytes):
        message = stderr.decode("utf-8", errors="replace")
    else:
        message = stderr or ""
    return message[-_MAX_STDERR:].strip()


def _rhwp_json(path: Path, command: str) -> dict[str, object]:
    executable = os.environ.get("RHWP_BIN", "rhwp")
    arguments = [executable, command, str(path), "--json"]
    if command == "export-text":
        arguments.extend(["--max-chars", "32000000"])
    try:
        result = subprocess.run(
            arguments,
            check=False,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=120,
        )
    except FileNotFoundError as exc:
        raise ExtractionError("HWP/HWPX를 처리하려면 rhwp 0.8.4 명령이 설치되어 있어야 합니다") from exc
    except subprocess.TimeoutExpired as exc:
        raise ExtractionError(f"rhwp {command} 시간이 초과되었습니다: {path.name}: {_bounded_stderr(exc.stderr)}") from exc

    if result.returncode:
        detail = _bounded_stderr(result.stderr)
        suffix = f": {detail}" if detail else ""
        raise ExtractionError(f"rhwp {command} 실패: {path.name} (exit {result.returncode}){suffix}")
    if len(result.stdout) > _MAX_RHWP_OUTPUT:
        raise ExtractionError("rhwp JSON 출력이 용량 제한을 초과했습니다")
    try:
        payload = json.loads(result.stdout)
    except (TypeError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ExtractionError(f"rhwp JSON 출력이 잘못되었습니다: {path.name}") from exc
    if not isinstance(payload, dict) or payload.get("schemaVersion") != "1.0":
        raise ExtractionError("rhwp JSON 스키마 버전이 지원되지 않습니다")
    return payload


def _extract_text_payload(path: Path) -> str:
    payload = _rhwp_json(path, "export-text")
    if payload.get("truncated") is not False:
        raise ExtractionError("rhwp 텍스트 출력이 잘렸습니다")
    page_count = payload.get("pageCount")
    pages = payload.get("pages")
    if isinstance(page_count, bool) or not isinstance(page_count, int) or page_count < 0:
        raise ExtractionError("rhwp JSON 페이지 수가 잘못되었습니다")
    if not isinstance(pages, list) or page_count != len(pages):
        raise ExtractionError("rhwp JSON 페이지 수와 페이지 목록이 일치하지 않습니다")
    previous_page: int | None = None
    texts: list[str] = []
    for entry in pages:
        if not isinstance(entry, dict):
            raise ExtractionError("rhwp JSON 페이지 항목이 잘못되었습니다")
        page = entry.get("page")
        text = entry.get("text")
        if isinstance(page, bool) or not isinstance(page, int) or (previous_page is not None and page <= previous_page):
            raise ExtractionError("rhwp JSON 페이지 순서가 잘못되었습니다")
        if not isinstance(text, str):
            raise ExtractionError("rhwp JSON 페이지 텍스트가 잘못되었습니다")
        previous_page = page
        texts.append(text)
    output = "\n".join(texts).strip()
    if not output:
        raise ExtractionError("rhwp가 빈 텍스트를 반환했습니다")
    return output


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


def structure_table(table: dict) -> dict:
    cells = table.get("cells")
    if not isinstance(cells, list) or table.get("cellCount") != len(cells) or any(
        not isinstance(cell, dict) or not isinstance(cell.get("text"), str)
        or not isinstance(cell.get("isHeader"), bool) or not isinstance(cell.get("nested", []), list)
        for cell in cells
    ):
        return {**table, "fallback": "rhwp JSON 표의 셀 목록 또는 필드가 잘못되었습니다"}
    cells = [
        {**cell, "text": normalize_punctuation(cell["text"]),
         "nested": [structure_table(child) for child in cell.get("nested", [])]}
        for cell in cells
    ]
    structured = {**table, "cells": cells}
    grid, errors = table_grid(structured)
    header_rows = 0
    while header_rows < len(grid) and any(
        index is not None and cells[index]["isHeader"] for index in grid[header_rows]
    ):
        header_rows += 1
    corner = grid[0][0] if grid else None
    label_cols = cells[corner]["colSpan"] if corner is not None else 0
    values = [
        [_dehyphenate_cell_text(cells[index]["text"]) if index is not None else "" for index in row]
        for row in grid
    ]
    matrix = _matrix(values, header_rows, label_cols)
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
        legacy = _legacy_matrix(values, len(table["header_rows"]))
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
    """중첩 표가 놓였던 셀 내 문단 번호(containerPath 마지막 요소)를 돌려준다."""
    path = item.get("containerPath")
    if isinstance(path, list) and path and isinstance(path[-1], dict):
        anchor = path[-1].get("paragraph")
        if not isinstance(anchor, bool) and isinstance(anchor, int) and anchor >= 0:
            return anchor
    return None


def _nested_cell_lines(text: str, nested: list[dict], *, legacy_labels: bool = False) -> list[str]:
    """셀 문단 흐름의 원래 자리에 그 셀의 중첩 표를 되살린다.

    rhwp의 containerPath가 표가 차지하던 문단 번호를 주므로 그 위치(빈 줄)에
    표를 넣는다. 앵커가 없거나 범위를 벗어나면 셀 뒤에 잇는다. 표가 놓인 셀에서
    바로 렌더링해 다른 셀로 옮겨 붙지 않게 한다.
    """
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
    if anchored:
        pieces: list[str] = []
        for index, paragraph in enumerate(paragraphs):
            tables = anchored.get(index)
            if tables is None:
                pieces.append(paragraph)
                continue
            if paragraph.strip():
                pieces.append(paragraph)
            pieces.extend(tables)
        body = "\n".join(pieces).strip()
    else:
        body = text.strip()
    return [line for line in [body, *pending] if line]


def _table_lines(
    table: object, *, legacy_labels: bool = False, criterion_rows: list[tuple[int, int, int]] | None = None,
) -> list[str]:
    if not isinstance(table, dict):
        raise ExtractionError("rhwp JSON 표 항목이 잘못되었습니다")
    rows = table.get("rows")
    cols = table.get("cols")
    cells = table.get("cells")
    cell_count = table.get("cellCount")
    if (isinstance(rows, bool) or not isinstance(rows, int) or rows < 0
            or isinstance(cols, bool) or not isinstance(cols, int) or cols < 0
            or not isinstance(cells, list) or cell_count != len(cells)):
        raise ExtractionError("rhwp JSON 표 구조가 잘못되었습니다")
    grouped: dict[int, list[tuple[int, bool, str, int, list[dict]]]] = {}
    seen: set[tuple[int, int]] = set()
    for cell in cells:
        if not isinstance(cell, dict):
            raise ExtractionError("rhwp JSON 표 셀이 잘못되었습니다")
        row, column, text, is_header = cell.get("row"), cell.get("col"), cell.get("text"), cell.get("isHeader")
        row_span, col_span = cell.get("rowSpan"), cell.get("colSpan")
        if (isinstance(row, bool) or not isinstance(row, int) or not 0 <= row < rows
                or isinstance(column, bool) or not isinstance(column, int) or not 0 <= column < cols
                or isinstance(row_span, bool) or not isinstance(row_span, int) or row_span < 1
                or isinstance(col_span, bool) or not isinstance(col_span, int) or col_span < 1
                or not isinstance(is_header, bool) or not isinstance(text, str)
                or (row, column) in seen):
            raise ExtractionError("rhwp JSON 표 셀 필드가 잘못되었습니다")
        seen.add((row, column))
        nested = cell.get("nested", [])
        if not isinstance(nested, list) or not all(isinstance(item, dict) for item in nested):
            raise ExtractionError("rhwp JSON 중첩 표 구조가 잘못되었습니다")
        grouped.setdefault(row, []).append((column, is_header, text, col_span, nested))

    selected_columns = _comparison_columns(table)

    lines: list[str] = []
    position = 0
    for _, row_cells in sorted(grouped.items()):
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
                segments = _nested_cell_lines(text, nested, legacy_labels=legacy_labels)
                lines.extend(segments)
                position += sum(segment.count("\n") + 1 for segment in segments)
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


@dataclass
class PositionedTable:
    end: int
    table: dict


class ExtractedText(str):
    def __new__(
        cls, text: str, tables: list[PositionedTable], page_text: str = "",
        *, criterion_rows: tuple[tuple[int, int, int], ...] = (), source_paragraphs: str = "",
    ) -> ExtractedText:
        output = super().__new__(cls, normalize_punctuation(text))
        output.tables = tables
        output.page_text = page_text
        output.criterion_rows = criterion_rows
        output.source_paragraphs = normalize_punctuation(source_paragraphs)
        return output


def _paragraph_events(path: Path) -> list[tuple[tuple[int, int, int] | None, str]]:
    events = []
    with ZipFile(path) as archive:
        sections = sorted(
            (int(match[1]), name) for name in archive.namelist()
            if (match := re.fullmatch(r"Contents/section(\d+)\.xml", name))
        )
        if not sections:
            raise ExtractionError("HWPX 본문 구역을 찾지 못했습니다")
        for section, name in sections:
            root = ET.fromstring(archive.read(name))
            for paragraph, element in enumerate(root.findall("./{*}p")):
                parts = []
                tables = []
                for run in element.findall("./{*}run"):
                    for child in run:
                        tag = child.tag.rsplit("}", 1)[-1]
                        if tag == "t":
                            parts.append(child.text or "")
                            for inline in child:
                                parts.append({"lineBreak": "\n", "tab": "\t", "nbSpace": " "}.get(
                                    inline.tag.rsplit("}", 1)[-1], ""
                                ))
                                parts.append(inline.tail or "")
                        elif tag == "tbl":
                            tables.append(((section, paragraph, len(tables)), ""))
                events.append((None, "".join(parts)))
                events.extend(tables)
    return events


def _document_events(path: Path) -> list[tuple[tuple[int, int, int] | None, str]]:
    if path.suffix.lower() == ".hwpx":
        return _paragraph_events(path)
    with tempfile.TemporaryDirectory() as directory:
        converted = Path(directory) / "source.hwpx"
        executable = os.environ.get("RHWP_BIN", "rhwp")
        try:
            subprocess.run([executable, "export-hwpx", str(path), str(converted)],
                           check=True, stdin=subprocess.DEVNULL, capture_output=True, timeout=120)
        except (OSError, subprocess.SubprocessError) as exc:
            raise ExtractionError(f"HWP 본문 문단 변환 실패: {path.name}") from exc
        return _paragraph_events(converted)


def _table_position(table: dict) -> tuple[int, int, int]:
    return table["section"], table["paragraph"], table["control"]


def _table_is_criterion(table: dict) -> bool:
    headings = {re.sub(r"\s+", "", cell["text"]) for cell in table["cells"] if cell["row"] == 0}
    return "구분" in headings and any(heading.startswith("세부인정기준") for heading in headings)


def _tables_at_positions(tables: list[dict]) -> dict[tuple[int, int, int], dict]:
    result = {}
    ordinals: dict[tuple[int, int], int] = {}
    for table in sorted(tables, key=_table_position):
        section, paragraph, _ = _table_position(table)
        key = (section, paragraph)
        ordinal = ordinals.get(key, 0)
        result[section, paragraph, ordinal] = table
        ordinals[key] = ordinal + 1
    return result


def _reconstruct_tables(
    tables: list[dict], events: list[tuple[tuple[int, int, int] | None, str]], *, preserve_prose: bool = False
) -> ExtractedText:
    by_position = _tables_at_positions(tables)
    lines = []
    placements = []
    deferred = []
    criterion_rows = []
    comparison = False
    for position, text in events:
        if position is None:
            stripped = normalize_punctuation(text.strip())
            if stripped and (preserve_prose or _is_class_header(stripped) or _ACTION.search(stripped)):
                lines.extend(stripped.split("\n"))
            continue
        source = by_position.pop(position, None)
        if source is None:
            section, paragraph, ordinal = position
            deferred.append({"section": section, "paragraph": paragraph, "control": ordinal,
                             "index": -len(deferred) - 1, "fallback": "원본 위치에 대응하는 격자를 찾지 못했습니다"})
            continue
        try:
            table = structure_table(source)
            if table.get("fallback"):
                deferred.append(table)
                continue
            is_comparison = _comparison_columns(table) is not None
            if is_comparison and not comparison:
                lines.append("[변경]")
                comparison = True
            table_rows = []
            is_criterion = _table_is_criterion(table)
            has_body_column = any(cell["row"] == 0 and cell["col"] == 1
                                  and re.sub(r"\s+", "", cell["text"]).startswith("세부인정기준")
                                  for cell in table["cells"])
            if is_criterion or is_comparison:
                rendered = _table_lines(table, legacy_labels=not preserve_prose,
                                        criterion_rows=table_rows if has_body_column and not is_comparison else None)
                if is_comparison:
                    heading = next((cell["text"] for cell in table["cells"]
                                    if cell["isHeader"] and _is_class_header(cell["text"])), "")
                    if heading and heading != "[일반원칙]":
                        lines.append(heading)
            else:
                rendered = [_render_table_grid(table)]
        except (ExtractionError, KeyError, TypeError, ValueError) as exc:
            deferred.append({**source, "fallback": f"표의 셀 구조를 읽지 못했습니다 ({exc})"})
            continue
        criterion_rows.extend((len(lines) + start, len(lines) + body, len(lines) + end)
                              for start, body, end in table_rows)
        for segment in rendered:
            lines.extend(segment.split("\n"))
        placements.append(PositionedTable(len(lines), table))
    deferred.extend({**table, "fallback": "표의 본문 위치를 찾지 못했습니다"} for table in by_position.values())
    placements.extend(PositionedTable(-1, table) for table in deferred)
    return ExtractedText("\n".join(lines), placements, criterion_rows=tuple(criterion_rows))


def _has_positioned_criterion_layout(
    tables: list[dict], events: list[tuple[tuple[int, int, int] | None, str]]
) -> bool:
    try:
        if all(_comparison_columns(table) is not None for table in tables):
            return True
    except (TypeError, KeyError, ValueError):
        return False
    if any(not isinstance(table.get("cells"), list) for table in tables):
        return False
    by_position = _tables_at_positions(tables)
    unconsumed_header = False
    for position, text in events:
        if position is None:
            if _is_class_header(text):
                if unconsumed_header:
                    return False
                unconsumed_header = True
            continue
        table = by_position.pop(position, None)
        if not unconsumed_header or table is None:
            return False
        try:
            if not (_table_is_criterion(table) or _comparison_columns(table) is not None):
                return False
        except (TypeError, KeyError, ValueError):
            return False
        unconsumed_header = False
    return not unconsumed_header and not by_position


def extract_rhwp(path: Path, *, annex: bool = True) -> str:
    if not annex:
        return _extract_text_payload(path)
    payload = _rhwp_json(path, "export-tables")
    tables = payload.get("tables")
    if not isinstance(tables, list) or payload.get("tableCount") != len(tables):
        raise ExtractionError("rhwp JSON 표 목록이 잘못되었습니다")
    if not tables:
        page_text = _extract_text_payload(path)
        if re.search(r"\(품명\s*:", normalize_punctuation(page_text)):
            try:
                paragraphs = "\n".join(text for position, text in _document_events(path) if position is None)
                return ExtractedText(page_text, [], source_paragraphs=paragraphs)
            except (ExtractionError, BadZipFile, ET.ParseError, OSError):
                pass
        return page_text
    try:
        events = _document_events(path)
    except (BadZipFile, ET.ParseError, OSError) as exc:
        raise ExtractionError(f"본문 문단 추출 실패: {path.name}") from exc
    if _has_positioned_criterion_layout(tables, events):
        return _reconstruct_tables(tables, events)
    reconstructed = _reconstruct_tables(tables, events, preserve_prose=True)
    return ExtractedText(reconstructed, reconstructed.tables, _extract_text_payload(path),
                         criterion_rows=reconstructed.criterion_rows)


def extract_pdf(path: Path) -> str:
    try:
        reader = PdfReader(str(path))
        return ExtractedText("\n".join(page.extract_text() or "" for page in reader.pages).strip(), [])
    except Exception as exc:
        raise ExtractionError(f"PDF 텍스트 추출 실패: {path.name}: {exc}") from exc


def extract_document(path: Path, document_format: str, *, annex: bool = True) -> str:
    document_format = document_format.lower()
    if document_format in {"hwpx", "hwp"}:
        text = extract_rhwp(path, annex=annex)
    elif document_format == "pdf":
        text = extract_pdf(path)
    else:
        raise ExtractionError(f"지원하지 않는 문서 형식입니다: {document_format}")
    return text if isinstance(text, ExtractedText) else normalize_punctuation(text)
