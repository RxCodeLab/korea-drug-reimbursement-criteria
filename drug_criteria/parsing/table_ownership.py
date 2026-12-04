from __future__ import annotations

import re
import unicodedata
from bisect import bisect_right
from collections import defaultdict
from typing import Any, Iterator

from drug_criteria.contracts.criteria_constants import FORM_SUFFIX, RE_PUMMYEONG
from drug_criteria.contracts.text_normalization import normalize_punctuation
from drug_criteria.parsing.table_grid import _comparison_columns, _criterion_headings, structure_table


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


def _attach_tables(placements, owners: list[tuple[int, dict | None]]) -> None:
    for item, owner, row_owners, footer in table_ownership(placements, owners):
        table = item.table
        distinct_owners = set(row_owners.values())
        projections = _criterion_table_projections(table, row_owners, footer) if len(distinct_owners) > 1 else {}
        if not projections and None not in distinct_owners and owner >= 0 and owners[owner][1] is not None:
            projections[owner] = table
        for index, projection in projections.items():
            owners[index][1].setdefault("tables", []).append(projection)


def _footer_owners(table: dict, rows: dict[int, int | None], entries: list[dict | None]) -> dict[int, set[int]]:
    if not rows:
        return {}
    footer = criterion_footer_rows(table, rows)
    if not footer:
        return {}
    names = defaultdict(set)
    owners = set(rows.values()) - {None}
    for owner in owners:
        name = RE_PUMMYEONG.split(entries[owner]["title"])[0].strip()
        for alias in {name, FORM_SUFFIX.sub("", name)}:
            key = re.sub(r"\s+", " ", alias).casefold()
            if key:
                names[key].add(owner)
    selected = {}
    for cell in table["cells"]:
        row = cell["row"]
        if row in footer:
            text = cell["text"].lstrip()
            heading = text.partition("\n")[0]
            if re.fullmatch(r"※\s*관련\s*근거\s*", heading):
                text = heading
            selected[row] = _named_owners(text, names) or owners
    return selected


def _named_owners(text: str, names: dict[str, set[int]]) -> set[int]:
    text = re.sub(r"\s+", " ", text).casefold()
    matches = []
    for name, owners in names.items():
        for mention in re.finditer(rf"(?<!\w){re.escape(name)}(?![a-z0-9_])", text):
            matches.append((mention.start(), mention.end(), owners))
    selected = set()
    spans = []
    for start, end, owners in sorted(matches, key=lambda match: match[0] - match[1]):
        if any(start < previous_end and previous_start < end for previous_start, previous_end in spans):
            continue
        spans.append((start, end))
        selected.update(owners)
    return selected


def table_ownership(
    placements, owners: list[tuple[int, dict | None]],
) -> Iterator[tuple[Any, int, dict[int, int | None], dict[int, set[int]]]]:
    starts = [start for start, _ in owners]
    entries = [entry for _, entry in owners]
    for item in placements:
        stop = bisect_right(starts, item.end - 1)
        owner = stop - 1
        table = item.table
        local = range(bisect_right(starts, item.start - 1), stop)
        cell_titles = {}
        for cell, (start, end) in item.cell_lines.items():
            cell_start = item.start + start
            cell_end = item.start + end
            first = bisect_right(starts, cell_start - 1)
            last = bisect_right(starts, cell_end - 1)
            if last == first + 1 and entries[first] and "title_end" in entries[first]:
                title_end = min(entries[first]["title_end"], cell_end)
                if title_end > cell_start:
                    cell_titles[cell] = first, title_end - cell_start
        row_owners = criterion_row_owners(table, entries, local, cell_titles)
        distinct_owners = set(row_owners.values())
        if len(distinct_owners) == 1 and None not in distinct_owners:
            owner = next(iter(distinct_owners))

        yield item, owner, row_owners, _footer_owners(table, row_owners, entries)


def _criterion_table_projections(
    table: dict, row_owners: dict[int, int | None], footer: dict[int, set[int]],
) -> dict[int, dict]:
    by_owner: dict[int, list[int]] = defaultdict(list)
    for row, owner in row_owners.items():
        if owner is None:
            return {}
        by_owner[owner].append(row)
    shared_rows = range(min(row_owners))
    projections = {}
    for owner, rows in by_owner.items():
        shared_footer = sorted(row for row, indices in footer.items() if indices == by_owner.keys())
        criterion_footer = sorted(row for row, indices in footer.items() if owner in indices and row not in shared_footer)
        source_rows = [*shared_rows, *rows, *sorted(shared_footer + criterion_footer)]
        row_indices = {row: index for index, row in enumerate(source_rows)}
        cells = []
        for cell in table["cells"]:
            row = cell["row"]
            covered = range(row, row + cell["rowSpan"])
            if not any(position in row_indices for position in covered):
                continue
            if not all(position in row_indices for position in covered):
                return {}
            cells.append({**cell, "row": row_indices[row], "source_row": row})
        projection = structure_table(
            {**table, "rows": len(source_rows), "cellCount": len(cells), "cells": cells},
            shared_header_rows=len(shared_rows),
        )
        if projection.get("grid_errors"):
            return {}
        projections[owner] = {**projection, "source_rows": rows,
                              **({"shared_footer_rows": shared_footer} if shared_footer else {}),
                              **({"criterion_footer_rows": criterion_footer} if criterion_footer else {})}
    return projections
