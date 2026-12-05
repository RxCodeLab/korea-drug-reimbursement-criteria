from __future__ import annotations

import re
from bisect import bisect_right
from collections import defaultdict
from typing import Any

from drug_criteria.contracts.criteria_constants import RE_ANNEX_START, RE_PUMMYEONG, norm_title
from drug_criteria.contracts.text_normalization import normalize_punctuation
from drug_criteria.parsing.annex_titles import (
    GENERAL_TITLE_LINE_MAX,
    RE_BODY_START,
    RE_CLASS_HEADER,
    RE_INLINE_DOSAGE_TITLE,
    RE_ITEM_NO,
    RE_KOREAN_DOSAGE_TITLE,
    RE_NUMBERED_CONDITION,
    RE_PAGE_NUMBER,
    RE_RUNNING_HEADER,
    _DOSAGE_FORM,
    _artifact_follows,
    _compact,
    _is_body_start,
    _is_layout_artifact,
    _join_title_lines,
    _page_title_continuation,
    _product_label_end,
    _product_ranges,
    _restore_title_tail,
    _source_product_spacing,
    _title_after_class_header,
)
from drug_criteria.parsing.table_ownership import _attach_tables, table_ownership
from drug_criteria.parsing.table_placement import matrix_tables, replace_flat_matrix


RE_ACTION = re.compile(r"\[\s*(신\s*설|변\s*경|삭\s*제)\s*\]")
RE_ACTION_HEADING = re.compile(
    r"(?:(?:[ⅠⅡⅢⅣⅤ]\.\s*약제\s*)?(?:\.|\d+\.)\s*약제별\s*세부인정\s*기준\s*및\s*방법\s*)?"
    + RE_ACTION.pattern
)
RE_ACTION_HEADING_START = re.compile(r"^(?:[ⅠⅡⅢⅣⅤ]\.(?:$|\s*약제)|(?:\d+\.|\.)(?:$|\s*약제별))")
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
    margin_lines: set[int] | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Criteria blocks, and the other annex sections that follow a '[별지 N]' marker (title, body)."""
    lines = normalize_punctuation(text).split("\n")
    if margin_lines is None:
        margin_lines = getattr(text, "margin_lines", ())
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
        # Keep page markers available to criterion title recovery while omitting them from annex prose.
        elif section is not None and i not in margin_lines:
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
    placements = getattr(text, "tables", ())
    if source_ownership is not None:
        ends = [start for start, _ in owners[1:]] + [text.count("\n") + 1]
        for item, _, rows, footer in table_ownership(placements, owners):
            position_owner = next((entry for (start, entry), end in zip(owners, ends)
                                   if start <= item.start < end), None)
            source_ownership[item.table["index"]] = (
                {row: owners[owner][1] if owner is not None else None for row, owner in rows.items()},
                {row: [owners[owner][1] for owner in indices] for row, indices in footer.items()},
                position_owner,
            )
    _attach_tables(placements, owners)
    for entry in result:
        del entry["title_end"]
    return result, other_sections


def _existing_annex_text(
    parsed: list[dict], page_text: str, replacements: dict[int, dict] | None = None, page_ranges=None,
    *, margin_lines: set[int] | None = None,
) -> tuple[list[dict], list[dict]]:
    entries, sections = split_annex(page_text, include_matching_title=True, keep_wrap_spacing=False,
                                   source_ranges=page_ranges, margin_lines=margin_lines)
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
