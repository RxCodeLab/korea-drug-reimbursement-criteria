from __future__ import annotations

from drug_criteria.contracts.table_records import (
    TableStructureError,
    _dehyphenate_cell_text,
    _nested_anchor,
    table_grid,
    tables_with_paths,
    view_ranges,
    walk_tables,
)
from drug_criteria.parsing.table_grid import _comparison_columns, _render_table_grid, _table_is_criterion, criterion_body_column, structure_table
from drug_criteria.parsing.table_ownership import (
    criterion_footer_rows,
    criterion_row_owners,
)
from drug_criteria.parsing.table_placement import (
    _table_lines,
    cells_in_prose,
    compact_span,
    matrix_tables,
    replace_flat_matrix,
    resolve_entry_views,
)
from drug_criteria.site.presentation.tables import body_views, browser_table_views, human_view
from drug_criteria.storage.table_text import fact_text, llm_view, parse_llm_view, round_trip_error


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
