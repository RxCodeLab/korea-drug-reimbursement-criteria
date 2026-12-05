from __future__ import annotations

from drug_criteria.contracts.public_paths import annex_page_path
from drug_criteria.contracts.table_records import _dehyphenate_cell_text, view_ranges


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


def browser_entry_fields(entry: dict, body: str) -> dict:
    tables = entry.get("tables", ())
    views = browser_table_views(body, tables, entry["title"])
    return {
        **({"table_views": views} if views else {}),
        **({"annex_path": annex_page_path(entry)} if entry.get("action") == "annex" and not entry["class_no"] and tables else {}),
    }
