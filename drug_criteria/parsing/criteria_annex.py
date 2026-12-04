from __future__ import annotations

import re
from bisect import bisect_right
from collections import Counter, defaultdict
from typing import Iterator

from drug_criteria.contracts.criteria_constants import FORM_SUFFIX, RE_ANNEX_START, RE_PUMMYEONG, norm_title
from drug_criteria.parsing.documents import ExtractedText, ExtractionError, PositionedTable, align_line_cells
from drug_criteria.parsing.outline import heading_path
from drug_criteria.parsing.shared_qa import copy_blocks, plan_blocks
from drug_criteria.parsing.tables import (
    criterion_footer_rows, criterion_row_owners, entry_views, matrix_tables,
    replace_flat_matrix, structure_table, view_ranges,
)
from drug_criteria.contracts.text_normalization import normalize_punctuation


# These patterns expect text already passed through documents.normalize_punctuation (ASCII punctuation).
RE_CLASS_HEADER = re.compile(r"^\[(\d{3}|일반원칙)\]\s*(\S.*)$")
RE_ITEM_NO = re.compile(r"^\[(\d{3}|일반원칙)\]$")
RE_ACTION = re.compile(r"\[\s*(신\s*설|변\s*경|삭\s*제)\s*\]")
RE_ACTION_HEADING = re.compile(
    r"(?:(?:[ⅠⅡⅢⅣⅤ]\.\s*약제\s*)?(?:\.|\d+\.)\s*약제별\s*세부인정\s*기준\s*및\s*방법\s*)?"
    + RE_ACTION.pattern
)
RE_ACTION_HEADING_START = re.compile(r"^(?:[ⅠⅡⅢⅣⅤ]\.(?:$|\s*약제)|(?:\d+\.|\.)(?:$|\s*약제별))")
RE_DOSAGE_FORM = re.compile(r"^(?:복합)?(?:경구|주사|흡입|외용)제$")
RE_NUMBERED_CONDITION = re.compile(r"^\d+[.)]")
RE_PAGE_NUMBER = re.compile(r"^-\s*\d+\s*-$")
# First body line that directly follows a title; it is not part of the title.
RE_BODY_START = re.compile(r"^(허가사항|식품의약품안전처장|각\s*약제|동\s*약제|약값|아래와|[○※●□■-]\s*\S)")
# Running page header repeated at the top of annex pages.
RE_RUNNING_HEADER = re.compile(r"^[ⅠⅡⅢⅣⅤ]\.\s*약제")
_PRODUCT_LABEL = r"\(품명\s*:[^()\[\]\n]*(?:\n[^()\[\]]+)?\)"
_DRUG_HEAD = r"[A-Za-z0-9][A-Za-z0-9.%+αβⅧ, /\t\n-]*"
_DOSAGE_FORM = r"(?:(?:복합)?(?:경구|주사|흡입|외용)제|제제|패취제)"
RE_INLINE_DOSAGE_TITLE = re.compile(rf"{_DRUG_HEAD}\s*{_DOSAGE_FORM}")
RE_KOREAN_DOSAGE_TITLE = re.compile(rf"[가-힣][가-힣A-Za-z0-9.%+αβⅧ, /\t-]*\s+{_DOSAGE_FORM}")
RE_PRODUCT_TITLE_TAIL = re.compile(
    rf"(?:{_DRUG_HEAD}\s*(?:{_DOSAGE_FORM}\s*)?|{_DOSAGE_FORM}\s*)?{_PRODUCT_LABEL}"
    r"(?:,[ \t]*|(?=[ \t]*(?:\n|$)))"
)
RE_STRENGTH_TITLE_TAIL = re.compile(r"^\d+(?:\.\d+)?\s*(?:mg|밀리그램)\b", re.I)
RE_DISPLACED_LABEL_END = re.compile(r"(?:등[ \t]*\)|[가-힣A-Za-z0-9-]+[ \t]*\n[ \t]*\))(?=\n|$)")
_PUBLISHED_IDENTITIES = {
    ("528cc6985d40def09b8f95334ed64ccd0ed7c00895dd457c1b25f84f2289dcf2",
     "[245]budesonide(micronized)2.3mg제제"): "[245]budesonide(micronized)",
    ("046283b5f2facf17fa7e53aa04c9bf2724f32885d1e9aecf7ac1195c488b1485",
     "[131]triamcinoloneacetonide주사제"): "[131]triamcinolone",
    ("b9487adefadfeee13cc8e3f520d0abee55b6907d60c76dd64932d29603ea31ee",
     "[일반원칙]일회용인공누액제sodiumhyaluronate"): "[일반원칙]일회용인공누액제",
}
GENERAL_TITLE_LINE_MAX = 12
# Shorter sections after an annex marker are leftover headers, not content.
MIN_ANNEX_SECTION_CHARS = 200


def _clean_body(lines: list[str], class_no: str, title: str, *, keep_wrap_spacing: bool) -> str:
    compact_title = re.sub(r"\s+", "", title)
    compact_base_title = re.sub(r"\s+", "", title.split("(", 1)[0])
    artifacts = {
        f"[{class_no}]",
        compact_title,
        compact_base_title,
        f"[{class_no}]{compact_title}",
        f"[{class_no}]{compact_base_title}",
        "구분",
        "세부인정기준및방법",
    }
    cleaned: list[str] = []
    for line in lines:
        stripped = line.strip()
        compact = re.sub(r"\s+", "", stripped)
        if RE_PAGE_NUMBER.fullmatch(stripped) or compact in artifacts:
            continue
        if not stripped and (not cleaned or not cleaned[-1]):
            continue
        cleaned.append(line if keep_wrap_spacing and stripped else line.rstrip())
    while cleaned and not cleaned[-1]:
        cleaned.pop()
    return "\n".join(cleaned).strip()


def _is_layout_artifact(line: str) -> bool:
    """Page numbers, table headers and blank lines."""
    compact = re.sub(r"\s+", "", line)
    return not compact or compact in {"구분", "세부인정기준및방법"} or RE_PAGE_NUMBER.fullmatch(line.strip()) is not None


def _artifact_follows(lines: list[str], start: int, window: int = 4) -> bool:
    """True when a page number or table header follows shortly, i.e. a page break is near."""
    return any(
        _is_layout_artifact(lines[k]) and lines[k].strip()
        for k in range(start, min(len(lines), start + window))
    )


def _is_body_start(line: str) -> bool:
    return bool(RE_BODY_START.match(line) or RE_NUMBERED_CONDITION.match(line))


def _product_label_end(lines: list[str], start: int) -> int | None:
    """Find the end of a parenthesized product label, including wrapped lines."""
    if start >= len(lines) or not RE_PUMMYEONG.match(lines[start].strip()):
        return None
    balance = 0
    for i in range(start, min(len(lines), start + 8)):
        line = lines[i].strip()
        if _is_body_start(line) or line.startswith("[") or _is_layout_artifact(line):
            break
        balance += line.count("(") - line.count(")")
        if balance <= 0:
            return i + 1 if balance == 0 and line.rstrip(",").endswith(")") else None
    return None


def _title_after_class_header(lines: list[str], start: int) -> int | None:
    while start < len(lines) and _is_layout_artifact(lines[start]):
        start += 1
    if start >= len(lines):
        return None
    title = lines[start].strip()
    if title.startswith(("[", "(")) or _is_body_start(title):
        return None
    return start if _product_label_end(lines, start + 1) is not None else None


def _page_title_continuation(lines: list[str], page: int) -> tuple[list[str], int] | None:
    start = page + 3
    if start >= len(lines):
        return None
    table_header = [re.sub(r"\s+", "", line) for line in lines[page + 1:start]]
    if table_header != ["구분", "세부인정기준및방법"]:
        return None
    label = start + 1 if RE_DOSAGE_FORM.fullmatch(lines[start].strip()) else start
    end = _product_label_end(lines, label)
    if end is None:
        return None
    return lines[start:end], end


def _action_heading_at(
    lines: list[str], start: int, body_positions: set[int], title_positions: set[int],
) -> tuple[str, int] | None:
    if start in body_positions:
        return None
    opening = lines[start].strip()
    if not (RE_ACTION_HEADING.fullmatch(opening) or RE_ACTION_HEADING_START.match(opening)):
        return None
    heading = ""
    for end in range(start, min(start + 6, len(lines))):
        if end in body_positions:
            break
        heading += " " + lines[end].strip()
        match = RE_ACTION_HEADING.fullmatch(heading.strip())
        if match:
            following = end + 1
            while following < len(lines) and _is_layout_artifact(lines[following]):
                following += 1
            if following < len(lines) and (following in title_positions
                                           or RE_ITEM_NO.fullmatch(lines[following].strip())
                                           or RE_CLASS_HEADER.fullmatch(lines[following].strip())
                                           or RE_ACTION_HEADING.fullmatch(lines[following].strip())):
                return re.sub(r"\s", "", match[1]), end + 1
            break
    return None


def _table_header_before(lines: list[str], start: int) -> bool:
    previous = [re.sub(r"\s+", "", line) for line in lines[max(0, start - 6):start] if line.strip()]
    if previous and RE_CLASS_HEADER.fullmatch(previous[-1]):
        previous.pop()
    return previous[-2:] == ["구분", "세부인정기준및방법"]


def split_blocks(text: str) -> list[dict[str, str]]:
    return split_annex(text)[0]


def split_annex(
    text: str, *, include_matching_title: bool = False, keep_wrap_spacing: bool = True,
    source_ownership: dict | None = None, source_ranges: dict | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Criteria blocks, and the other annex sections that follow a '[별지 N]' marker (title, body)."""
    lines = normalize_punctuation(text).split("\n")
    keep_wrap_spacing = keep_wrap_spacing and getattr(text, "keep_wrap_spacing", True)
    row_spans = getattr(text, "criterion_rows", ())
    title_positions = {start for start, _, _ in row_spans}
    body_positions = {line for _, start, end in row_spans for line in range(start, end)}
    action_headings = {i: heading for i in range(len(lines))
                       if (heading := _action_heading_at(lines, i, body_positions, title_positions))}
    blocks: list[dict[str, Any]] = []
    sections: list[tuple[int, list[str]]] = []
    section: list[str] | None = None
    action = ""
    active_class = ""
    class_header = ""
    # When several class headers appear on one page, each item keeps the header of its own class number.
    class_headers: dict[str, str] = {}
    current: dict[str, Any] | None = None
    i = 0
    while i < len(lines):
        source_line = lines[i].lstrip()
        line = source_line.rstrip()
        if i in body_positions and current is not None:
            current["body_lines"].append(lines[i])
            i += 1
            continue
        if RE_ANNEX_START.match(line):
            if current:
                blocks.append(current)
                current = None
            section = [line]
            sections.append((i, section))
            i += 1
            continue
        if i in action_headings:
            action, i = action_headings[i]
            continue
        match = RE_CLASS_HEADER.match(source_line) if i not in body_positions else None
        title_start = i + 1
        item = RE_ITEM_NO.match(line) if i not in body_positions else None
        steroid_header = None
        if line == "[245]]" and class_header == "[245] 부신호르몬제" and current:
            steroid_start = i + 1
            while steroid_start < len(lines) and not lines[steroid_start].strip():
                steroid_start += 1
            if (current["class_no"] == "218" and current["title"].startswith("Evolocumab 주사제")
                    and steroid_start < len(lines)
                    and lines[steroid_start].strip() == "스테로이드 주사제 (품명: 제일덱사메타손주사액 등)"):
                item = RE_ITEM_NO.fullmatch("[245]")
                steroid_header = class_header
                class_header = class_headers["245"] = line
                match = None
                title_start = steroid_start
        header_item = None
        general_table_heading = (
            match and match.group(1) == "일반원칙" and title_start < len(lines)
            and lines[title_start].strip() == "[표]" and getattr(text, "tables", ())
        )
        next_line = lines[title_start].strip() if title_start < len(lines) else ""
        inline_title = match and (
            i in title_positions or RE_PUMMYEONG.search(line) or general_table_heading
            or RE_INLINE_DOSAGE_TITLE.fullmatch(match[2].strip())
            or (RE_KOREAN_DOSAGE_TITLE.fullmatch(match[2].strip())
                and line != class_headers.get(match[1])
                and (action == "삭제" or _is_body_start(next_line) or RE_PUMMYEONG.match(next_line)
                     or (next_line and not next_line.startswith("[") and next_line.endswith("."))))
        )
        if match and not inline_title:
            active_class = match[1]
            class_header = line
            class_headers[match[1]] = line
            inferred_start = _title_after_class_header(lines, title_start) if match[1] != "일반원칙" else None
            if inferred_start is None:
                i += 1
                continue
            header_item = match
            title_start = inferred_start
        inline_item = match if not item and inline_title else None
        marker = item or inline_item or header_item
        number = marker[1] if marker else active_class if i in title_positions else ""
        if number:
            active_class = number
            if marker is None:
                title_start = i
            if (current and i not in title_positions and action == current["action"]
                    and number == current["class_no"] and _table_header_before(lines, i)):
                start = i if inline_item else title_start
                if start < len(lines):
                    label_end = _product_label_end(lines, start + 1) or start + 1
                    candidate_title = " ".join([inline_item[2] if inline_item else lines[start],
                                               *lines[start + 1:label_end]])
                    candidate = re.sub(r"\s+", "", candidate_title)
                    previous = re.sub(r"\s+", "", current["title"])
                    if candidate and (candidate == previous or candidate == previous.split("(" if number == "일반원칙" else "(품명", 1)[0]):
                        i = label_end
                        continue
            if current:
                blocks.append(current)
            section = None
            title_lines: list[str] = [inline_item.group(2)] if inline_item else []
            # A page break can put the first body lines before the title; move them back into the body.
            displaced: list[str] = []
            j = title_start
            title_closed = bool(title_lines and title_lines[0].rstrip().endswith(")")
                                and title_lines[0].count("(") == title_lines[0].count(")"))
            while not title_closed and j < len(lines) and len(title_lines) < 8:
                candidate = lines[j].strip()
                if (j in body_positions or (j in title_positions and any(title_lines)) or j in action_headings
                        or RE_ITEM_NO.match(candidate) or RE_CLASS_HEADER.match(candidate)
                        or RE_ANNEX_START.fullmatch(candidate) or RE_NUMBERED_CONDITION.match(candidate)
                        or candidate == "[표]"):
                    break
                has_title = any(title_lines)
                if not has_title and _is_layout_artifact(candidate):
                    j += 1
                    continue
                if RE_BODY_START.match(candidate) and has_title:
                    break
                if (not has_title and (displaced or RE_BODY_START.match(candidate))
                        and len(displaced) < 3 and _artifact_follows(lines, j + 1)):
                    displaced.append(lines[j])
                    j += 1
                    continue
                if (has_title and i not in title_positions and j not in title_positions
                        and re.search(rf"{_DOSAGE_FORM}$", title_lines[-1].strip())
                        and candidate and not candidate.startswith("(") and not RE_PUMMYEONG.search(candidate)
                        and candidate.endswith(".")):
                    break
                title_lines.append(lines[j] if candidate else "")
                title = " ".join(title_lines).rstrip()
                if RE_PUMMYEONG.search(title) and title.endswith(")") and title.count("(") == title.count(")"):
                    j += 1
                    break
                if number == "일반원칙" and candidate:
                    j += 1
                    while j < len(lines) and len(title_lines) < 8:
                        continuation = lines[j].strip()
                        joined = " ".join(title_lines)
                        open_paren = joined.count("(") > joined.count(")")
                        if (not continuation or RE_ITEM_NO.match(continuation) or RE_CLASS_HEADER.match(continuation)
                                or j in body_positions or j in title_positions or j in action_headings
                                or RE_NUMBERED_CONDITION.match(continuation)
                                or RE_ANNEX_START.fullmatch(continuation)
                                or (RE_BODY_START.match(continuation) and not open_paren)):
                            break
                        if not (i in title_positions or open_paren or continuation.startswith("(")
                                or len(continuation) <= GENERAL_TITLE_LINE_MAX):
                            break
                        title_lines.append(lines[j])
                        j += 1
                    break
                j += 1
            title = _join_title_lines(title_lines)
            if number == "일반원칙":
                header_name = RE_CLASS_HEADER.match(class_headers.get("일반원칙", "") or "[일반원칙]")
                header_name = header_name.group(2).strip() if header_name else ""
                if header_name and re.sub(r"\s+", "", header_name) == re.sub(r"\s+", "", title):
                    title = header_name
                item_header = f"[일반원칙] {title}"
            else:
                # Only a header with the item's own class number; another class's header would mislabel it.
                item_header = steroid_header or class_headers.get(number, "")
            current = {"action": action, "class_no": number, "class_header": item_header,
                       "title": title, "body_lines": displaced, "start": i, "title_end": j}
            i = j
            continue
        if current is not None:
            if (RE_PAGE_NUMBER.fullmatch(line) and current["class_no"] != "일반원칙"
                    and not RE_PUMMYEONG.search(current["title"])):
                continuation = _page_title_continuation(lines, i)
                if continuation is not None:
                    title_lines, i = continuation
                    current["title"] = _join_title_lines(
                        [current["title"], *title_lines],
                    )
                    current["title_end"] = i
                    continue
            current["body_lines"].append(lines[i])
        elif section is not None:
            section.append(lines[i])
        i += 1
    if current:
        blocks.append(current)

    result: list[dict[str, Any]] = []
    owners = []
    for block in blocks:
        title = re.sub(r"\s+", " ", block["title"]).strip()
        body = _clean_body(block["body_lines"], block["class_no"], title, keep_wrap_spacing=keep_wrap_spacing)
        compact_title = re.sub(r"\s+", "", title)
        if (not title or compact_title in {"구분", "품명", "성분명"}
                or (not body and block["action"] != "삭제" and not RE_PUMMYEONG.search(title))):
            continue
        restored_title, body = _restore_title_tail(title, body, block["body_lines"], keep_wrap_spacing=keep_wrap_spacing)
        source_paragraphs = getattr(text, "source_paragraphs", "")
        restored_title = _source_product_spacing(restored_title, source_paragraphs)
        if keep_wrap_spacing:
            body = "\n".join(line.rstrip() for line in body.split("\n"))
        entry = {"action": block["action"], "class_no": block["class_no"],
                 "class_header": block["class_header"], "title": restored_title, "body": body,
                 "title_end": block["title_end"]}
        if include_matching_title and title != restored_title:
            entry["matching_title"] = title
        result.append(entry)
        owners.append((block["start"], entry))
    other_sections = []
    for start, section_lines in sections:
        section = _annex_section(section_lines)
        owners.append((start, section))
        if section:
            other_sections.append(section)
    owners.sort(key=lambda item: item[0])
    if source_ranges is not None:
        starts = sorted({block["start"] for block in blocks} | {start for start, _ in sections} | {len(lines)})
        for start, entry in owners:
            if entry is not None:
                source_ranges[id(entry)] = (entry.get("title_end", start), starts[bisect_right(starts, start)])
    if source_ownership is not None:
        ends = [start for start, _ in owners[1:]] + [text.count("\n") + 1]
        for item, _, rows, footer in table_ownership(text, owners):
            position_owner = next((entry for (start, entry), end in zip(owners, ends)
                                   if start <= item.start < end), None)
            source_ownership[item.table["index"]] = (
                {row: owners[owner][1] if owner is not None else None for row, owner in rows.items()},
                {row: [owners[owner][1] for owner in indices] for row, indices in footer.items()},
                position_owner,
            )
    _attach_tables(text, owners)
    for entry in result:
        del entry["title_end"]
    return result, other_sections


def _attach_tables(text: str, owners: list[tuple[int, dict | None]]) -> None:
    for item, owner, row_owners, footer in table_ownership(text, owners):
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
    text: str, owners: list[tuple[int, dict | None]],
) -> Iterator[tuple[PositionedTable, int, dict[int, int | None], dict[int, set[int]]]]:
    starts = [start for start, _ in owners]
    entries = [entry for _, entry in owners]
    for item in getattr(text, "tables", ()):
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


def _product_ranges(text: str) -> Iterator[tuple[int, int]]:
    last_end = 0
    for marker in RE_PUMMYEONG.finditer(text):
        if marker.start() < last_end:
            continue
        balance = 1
        for end in range(marker.end(), len(text)):
            if text[end] in "[]":
                break
            balance += (text[end] == "(") - (text[end] == ")")
            if not balance:
                yield marker.end(), end
                last_end = end
                break


def _compact(text: str) -> str:
    return re.sub(r"\s+", "", text)


def _source_product_spacing(title: str, source: str) -> str:
    labels: dict[str, set[str]] = defaultdict(set)
    for start, end in _product_ranges(source):
        original = re.sub(r"\s+", " ", source[start:end]).strip()
        labels[_compact(original)].add(original)
    for start, end in reversed(list(_product_ranges(title))):
        label = title[start:end]
        originals = labels.get(_compact(label), set())
        if len(originals) == 1:
            leading = label[:len(label) - len(label.lstrip())]
            trailing = label[len(label.rstrip()):]
            title = title[:start] + leading + next(iter(originals)) + trailing + title[end:]
    return title


def _existing_annex_text(
    parsed: list[dict], page_text: str, replacements: dict[int, dict] | None = None, page_ranges=None,
) -> tuple[list[dict], list[dict]]:
    entries, sections = split_annex(page_text, include_matching_title=True, keep_wrap_spacing=False,
                                   source_ranges=page_ranges)
    paired: dict[int, int] = {}
    available = set(range(len(entries)))
    for index, positioned in enumerate(parsed):
        for candidate in sorted(available):
            entry = entries[candidate]
            if (entry["class_no"], entry["action"], _compact(entry["title"])) == (
                positioned["class_no"], positioned["action"], _compact(positioned["title"])
            ):
                paired[index] = candidate
                available.remove(candidate)
                break

    for index, positioned in enumerate(parsed):
        if index in paired:
            continue
        number, title = positioned["class_no"], positioned["title"]
        identity = norm_title(number, title)
        same_class = [candidate for candidate in sorted(available) if entries[candidate]["class_no"] == number
                      and (not positioned["action"] or entries[candidate]["action"] == positioned["action"])]
        products = tuple(_compact(title[start:end]) for start, end in _product_ranges(title))
        matches = []
        for candidate in same_class:
            page_title = entries[candidate]["title"]
            page_products = tuple(_compact(page_title[start:end]) for start, end in _product_ranges(page_title))
            if (norm_title(number, page_title) == identity
                    and (not products or not page_products or products == page_products)):
                matches.append(candidate)
        if not matches and number == "일반원칙" and len(identity) >= len("[일반원칙]") + 5:
            matches = [candidate for candidate in same_class
                       if norm_title(number, entries[candidate]["title"]).startswith(identity)]
        if not matches:
            body = _compact(positioned["body"])[:80]
            if len(body) >= 40:
                matches = [candidate for candidate in same_class if _compact(entries[candidate]["body"]).startswith(body)]
        if len(matches) == 1:
            paired[index] = matches[0]
            available.remove(matches[0])

    insertions = defaultdict(list)
    for index, positioned in enumerate(parsed):
        if index not in paired:
            identity = norm_title(positioned["class_no"], positioned["title"])
            following = next((paired[i] for i in range(index + 1, len(parsed)) if i in paired
                              and positioned["action"] == parsed[i]["action"]
                              and identity == norm_title(parsed[i]["class_no"], parsed[i]["title"])), len(entries))
            insertions[following].append(positioned)
            continue
        entry = entries[paired[index]]
        if replacements is not None:
            replacements[id(positioned)] = entry
        title = positioned["title"]
        entry["title"] = _source_product_spacing(entry["title"], title)
        if "matching_title" in entry:
            entry["matching_title"] = _source_product_spacing(entry["matching_title"], title)
        tables = positioned.get("tables", [])
        if not tables:
            continue
        entry.setdefault("tables", []).extend(tables)
        for table in tables:
            for matrix in matrix_tables(table):
                body = replace_flat_matrix(entry["body"], matrix)
                if body is None:
                    entry["body"] = positioned["body"]
                    break
                entry["body"] = body
    merged = []
    for index, entry in enumerate(entries):
        merged.extend(insertions[index])
        merged.append(entry)
    return [*merged, *insertions[len(entries)]], sections


def _annex_section(lines: list[str]) -> dict[str, str] | None:
    marker, rest = lines[0], [line for line in lines[1:] if not RE_RUNNING_HEADER.match(line.strip())]
    body = "\n".join(line.rstrip() for line in rest).strip()
    body = re.sub(r"\n{3,}", "\n\n", body)
    if len(body) < MIN_ANNEX_SECTION_CHARS:
        return None
    heading = next((line.strip() for line in rest if line.strip() and not line.strip().startswith("[")), "")
    return {"title": f"{marker} {heading}".strip(), "body": body}


def _join_title_lines(lines: list[str]) -> str:
    title = ""
    for source in lines:
        line = source.strip()
        if not line:
            continue
        inside = title.count("(") > title.count(")")
        open_product = inside and RE_PUMMYEONG.search(title)
        split_latin = (inside and not open_product and re.search(r"[A-Za-z0-9]$", title)
                       and re.match(r"[A-Za-z0-9]", line))
        glue = "" if split_latin else " "
        title = f"{title}{glue}{line}" if title else line
    return title.strip()


def _restore_title_tail(
    title: str, body: str, source_lines: list[str], *, keep_wrap_spacing: bool,
) -> tuple[str, str]:
    def restore(start: int, end: int) -> tuple[str, str]:
        lines = body[start:end].splitlines()
        restored = _join_title_lines([title, *lines])
        restored = re.sub(r"\s+", " ", restored)
        if lines[-1].strip() == ")":
            restored = restored[:-2] + ")"
        if start == 0:
            end += re.match(r"(?:[ \t]*\n)*", body[end:]).end()
        elif body[end:].startswith("\n"):
            end += 1
        return restored, body[:start] + body[end:]

    open_product = RE_PUMMYEONG.search(title) and title.count("(") > title.count(")")
    if open_product:
        balance = title.count("(") - title.count(")")
        end = 0
        for line in body.splitlines(keepends=True):
            part = line.strip()
            if not part or (_is_body_start(part) and not RE_STRENGTH_TITLE_TAIL.match(part)):
                break
            balance += part.count("(") - part.count(")")
            end += len(line)
            if balance <= 0:
                if part.endswith(")"):
                    return restore(0, end - int(line.endswith("\n")))
                break
    else:
        end = 0
        while True:
            start = end + re.match(r"[ \t\n]*", body[end:]).end()
            match = RE_PRODUCT_TITLE_TAIL.match(body, start)
            if match is None:
                break
            end = match.end()
        if end:
            return restore(0, end)

    for page, line in enumerate(source_lines[:15]):
        if not RE_PAGE_NUMBER.fullmatch(line.strip()):
            continue
        header = [re.sub(r"\s+", "", line) for line in source_lines[page + 1:page + 3]]
        if header != ["구분", "세부인정기준및방법"]:
            continue
        after_header = "\n".join(
            line if keep_wrap_spacing else line.rstrip() for line in source_lines[page + 3:page + 8]
        )
        match = (RE_DISPLACED_LABEL_END.match(after_header) if open_product
                 else RE_PRODUCT_TITLE_TAIL.match(after_header))
        if match is not None:
            fragment = match.group()
            position = body.find("\n" + fragment + "\n") + 1
            if position > 0:
                return restore(position, position + len(fragment))
    return title, body


def _rendered_line_cells(entry, cells):
    if "source_body" not in entry:
        return cells
    source = entry["source_body"]
    origins = [cell for line, cell in zip(source.split("\n"), cells) for _ in range(len(line) + 1)]
    rendered = []
    offset = 0
    for table in view_ranges(entry["tables"]):
        view = table["view"]
        rendered.extend(origins[offset:view["source_start"]])
        rendered.extend([-1] * (view["end"] - view["start"]))
        offset = view["source_end"]
    rendered.extend(origins[offset:])
    positions = []
    offset = 0
    for line in entry["body"].split("\n"):
        matches = set(rendered[offset:offset + max(len(line), 1)])
        positions.append(next(iter(matches)) if len(matches) == 1 else -1)
        offset += len(line) + 1
    return positions


def parse_annex_entries(text: str, attachment: dict, qa_records=(), *, notice="", inspect=False):
    record, ownership, warnings = {}, {}, []
    ownership_positions = {} if inspect else None
    ranges, page_ranges = ({}, {}) if qa_records else (None, None)
    parsed, sections = split_annex(text, include_matching_title=True, source_ownership=ownership_positions,
                                   source_ranges=ranges)
    replacements = {}
    structural_entries = {(entry["title"], entry["body"]) for entry in [*parsed, *sections]}
    if page_text := getattr(text, "page_text", ""):
        parsed, old_sections = _existing_annex_text(parsed, normalize_punctuation(page_text), replacements, page_ranges)
        for section in sections:
            if not section.get("tables"):
                continue
            previous = next((item for item in old_sections if item["title"] == section["title"]), None)
            if previous is None:
                old_sections.append(section)
            else:
                previous["tables"] = section["tables"]
                replacements[id(section)] = previous
        sections = old_sections
    blocks = [*parsed, *sections]
    if ownership_positions is not None:
        indices = {id(entry): i for i, entry in enumerate(blocks)}

        def source_index(entry):
            return indices.get(id(replacements.get(id(entry), entry)))

        for table_index, (rows, footer, position_owner) in ownership_positions.items():
            ownership[table_index] = (
                {row: source_index(owner) for row, owner in rows.items()},
                {row: {source_index(owner) for owner in owners} for row, owners in footer.items()},
                source_index(position_owner),
            )
    placements = getattr(text, "tables", ())
    if placements:
        attached = {table["index"] for entry in blocks for table in entry.get("tables", ())}
        record["table_count"] = len(placements)
        record["unattached_tables"] = [
            item.table for item in placements if item.table["index"] not in attached
        ]
    if not parsed:
        raise ExtractionError("별지에서 유효한 기준 블록을 찾지 못했습니다")
    ranges = {id(replacements[key]) if key in replacements else key: span for key, span in (ranges or {}).items()}
    plans = plan_blocks(text, blocks, qa_records, ranges, page_ranges, notice, attachment, warnings if inspect else None)
    views = {id(owner): (resolved, paths) for owner, _, _, _, resolved, paths in plans}
    for entry in blocks:
        if tables := entry.get("tables"):
            source_body = entry["body"]
            resolved, paths = views.get(id(entry), (None, None))
            entry["body"], entry["tables"] = entry_views(
                source_body, entry["title"], tables, heading_path, paths=paths, resolved=resolved,
            )
            if entry["body"] != source_body:
                entry["source_body"] = source_body
    if getattr(text, "line_cells", None) is not None:
        record["cell_tables"] = text.cell_tables
        sources = [entry.get("source_body", entry["body"]) for entry in blocks]
        body = "\n".join(sources)
        positioned = list(zip(text.split("\n"), text.line_cells))
        projected = align_line_cells(positioned, body, ordered=True)
        page_projection = None
        if text.page_line_cells is not None:
            pages = list(zip(text.page_text.split("\n"), text.page_line_cells))
            page_projection = align_line_cells(pages, body, ordered=True)
        start = 0
        for entry, source in zip(blocks, sources):
            end = start + source.count("\n") + 1
            positions = projected[start:end]
            if page_projection is not None:
                preferred, fallback = page_projection[start:end], positions
                if (entry["title"], source) in structural_entries:
                    preferred, fallback = fallback, preferred
                positions = [primary if primary != -1 else secondary for primary, secondary in zip(preferred, fallback)]
            entry["line_cells"] = _rendered_line_cells(entry, positions) if source else []
            start = end
    row_counts: Counter[tuple[str, str]] = Counter()
    for block in parsed:
        key = norm_title(block["class_no"], block["title"])
        identity = _PUBLISHED_IDENTITIES.get((attachment["sha256"], key), key)
        block_key = identity, block["action"]
        row_counts[block_key] += 1
        row = row_counts[block_key]
        block.update(attachment_ordinal=attachment["ordinal"], attachment_sha256=attachment["sha256"],
                     block_identity=identity)
        if row > 1:
            block["row_ordinal"] = row
    for number, section in enumerate(sections, 1):
        section.update(action="annex", class_no="", class_header="", attachment_ordinal=attachment["ordinal"],
                       attachment_sha256=attachment["sha256"],
                       block_identity=f"__annex__{attachment['sha256']}__{number}")
    copy_blocks(plans)
    return blocks, record, ownership, warnings
