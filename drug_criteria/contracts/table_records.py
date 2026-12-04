from __future__ import annotations

import re


class TableStructureError(ValueError):
    pass


_HYPHEN_LINEBREAK = re.compile(r"([A-Za-z])-\s*\n\s*(?=[a-z])")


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


def _nested_anchor(item: dict) -> int | None:
    path = item.get("containerPath")
    if isinstance(path, list) and path and isinstance(path[-1], dict):
        anchor = path[-1].get("paragraph")
        if not isinstance(anchor, bool) and isinstance(anchor, int) and anchor >= 0:
            return anchor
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


def view_ranges(tables):
    return sorted((table for table in walk_tables(tables) if table.get("view", {}).get("inline")),
                  key=lambda table: table["view"]["start"])


_MATRIX_MARKS = frozenset({"인정", "불인정", "○", "◯", "×", "O", "X", "✓", "●", "△", "-"})


def _joined_label(parts: list[str]) -> str:
    unique: list[str] = []
    for part in parts:
        if part and (not unique or unique[-1] != part):
            unique.append(part)
    return " ".join(unique)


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
