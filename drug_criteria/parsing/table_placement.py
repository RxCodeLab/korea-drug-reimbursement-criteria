from __future__ import annotations

import re
from copy import deepcopy

from drug_criteria.contracts.table_records import TableStructureError, _nested_anchor, walk_tables
from drug_criteria.contracts.table_text import llm_view
from drug_criteria.contracts.text_normalization import normalize_punctuation
from drug_criteria.parsing.table_grid import _comparison_columns, _render_table_grid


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


def cells_in_prose(table: dict, compact_prose: str) -> bool:
    cells = [re.sub(r"\s+", "", normalize_punctuation(cell["text"]))
             for cell in table["cells"] if cell["text"].strip()]
    return bool(cells) and all(cell in compact_prose for cell in cells)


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
