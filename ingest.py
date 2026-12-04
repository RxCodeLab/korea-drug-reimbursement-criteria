from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import tempfile
import unicodedata
from bisect import bisect_right
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any, Iterator
from zipfile import BadZipFile, ZipFile

from common import (
    DATA, DB_PATH, LAW_ATTACHMENT_FORMAT_RANK, RAW, has_credential_query,
    supported_attachment_type, validate_notice_dates,
)
from documents import PARSER_VERSION, ExtractedText, ExtractionError, _render_table_grid, extract_document, normalize_punctuation

NORMALIZED = DATA / "normalized"
_SCHEMA_VERSION = 1
_REQUIRED_ROLES = {"annex", "notice"}
FTS_TABLE_SQL = (
    "CREATE VIRTUAL TABLE fts USING fts5(title, body, content='entries', "
    "content_rowid='id', tokenize='unicode61 remove_diacritics 2')"
)

# These patterns expect text already passed through documents.normalize_punctuation (ASCII punctuation).
RE_CLASS_HEADER = re.compile(r"^\[(\d{3}|일반원칙)\]\s*(\S.*)$")
RE_ITEM_NO = re.compile(r"^\[(\d{3}|일반원칙)\]$")
RE_ACTION = re.compile(r"\[\s*(신\s*설|변\s*경|삭\s*제)\s*\]")
RE_ACTION_HEADING = re.compile(
    r"(?:(?:[ⅠⅡⅢⅣⅤ]\.\s*약제\s*)?(?:\.|\d+\.)\s*약제별\s*세부인정\s*기준\s*및\s*방법\s*)?"
    + RE_ACTION.pattern
)
RE_ACTION_HEADING_START = re.compile(r"^(?:[ⅠⅡⅢⅣⅤ]\.(?:$|\s*약제)|(?:\d+\.|\.)(?:$|\s*약제별))")
RE_PUMMYEONG = re.compile(r"\(품명\s*:")
RE_DOSAGE_FORM = re.compile(r"^(?:복합)?(?:경구|주사|흡입|외용)제$")
RE_NUMBERED_CONDITION = re.compile(r"^\d+[.)]")
RE_PAGE_NUMBER = re.compile(r"^-\s*\d+\s*-$")
# First body line that directly follows a title; it is not part of the title.
RE_BODY_START = re.compile(r"^(허가사항|식품의약품안전처장|각\s*약제|동\s*약제|약값|아래와|[○※●□■-]\s*\S)")
# Starts another annex (e.g. the TB pre-review procedure after the last criterion). Ends the current criterion.
RE_ANNEX_START = re.compile(r"^\[별지\s*\d*\]$")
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


def _canonical(value: Any) -> bytes:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")


def _fingerprint(meta: dict[str, Any]) -> str:
    return hashlib.sha256(_canonical({"version": meta["version"], "attachments": meta["attachments"]})).hexdigest()


def _validate_meta(path: Path) -> dict[str, Any]:
    try:
        meta = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise RuntimeError(f"메타데이터가 잘못되었습니다: {path}") from exc
    if meta.get("schema_version") != _SCHEMA_VERSION or meta.get("complete") is not True:
        raise RuntimeError(f"메타데이터가 불완전하거나 지원하지 않는 형식입니다: {path}")
    version = meta.get("version")
    attachments = meta.get("attachments")
    required_version = {"행정규칙일련번호", "시행일자", "발령일자", "발령번호", "행정규칙명"}
    if not isinstance(version, dict) or not required_version <= version.keys() or not isinstance(attachments, list):
        raise RuntimeError(f"메타데이터가 표준 구조에 맞지 않습니다: {path}")
    try:
        validate_notice_dates(version)
    except ValueError as exc:
        raise RuntimeError(f"{path}: {exc}") from exc
    seen_ordinals: set[int] = set()
    for attachment in attachments:
        required = {"ordinal", "source_url", "original_name", "stored_name", "format", "role", "size", "sha256", "status"}
        if not isinstance(attachment, dict) or not required <= attachment.keys():
            raise RuntimeError(f"첨부파일 정보가 표준 구조에 맞지 않습니다: {path}")
        if attachment["status"] != "complete" or not supported_attachment_type(attachment):
            raise RuntimeError(f"지원하지 않거나 내용이 온전하지 않은 첨부파일입니다: {path}")
        if type(attachment["ordinal"]) is not int or attachment["ordinal"] in seen_ordinals:
            raise RuntimeError(f"첨부파일 순번이 중복되었거나 잘못되었습니다: {path}")
        if has_credential_query(str(attachment["source_url"])):
            raise RuntimeError(f"인증정보가 포함된 원본 URL은 허용되지 않습니다: {path}")
        seen_ordinals.add(attachment["ordinal"])
    return meta


def _normalized_stem(name: str) -> str:
    stem = unicodedata.normalize("NFKC", Path(name).stem).casefold()
    return re.sub(r"[^0-9a-z가-힣]+", "", stem)


def _rendition_content(path: Path, attachment: dict[str, Any]) -> str:
    if attachment["format"] != "hwpx":
        return attachment["sha256"]
    try:
        with ZipFile(path) as archive:
            members = [
                (item.filename, hashlib.sha256(archive.read(item)).hexdigest())
                for item in archive.infolist() if not item.is_dir()
            ]
    except (BadZipFile, OSError, RuntimeError):
        return attachment["sha256"]
    return hashlib.sha256(_canonical(sorted(members))).hexdigest()


def select_renditions(
    attachments: list[dict[str, Any]], version_dir: Path | None = None,
) -> list[dict[str, Any]]:
    groups: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for item in attachments:
        groups.setdefault((_normalized_stem(item["original_name"]), item["role"]), []).append(item)
    eligible = []
    for _, group in sorted(groups.items()):
        best_format: dict[str, int] = {}
        for item in group:
            stem = Path(item["original_name"]).stem
            rank = LAW_ATTACHMENT_FORMAT_RANK[item["format"]]
            best_format[stem] = min(best_format.get(stem, rank), rank)
        eligible.extend(item for item in sorted(group, key=lambda item: item["ordinal"])
                        if LAW_ATTACHMENT_FORMAT_RANK[item["format"]] == best_format[Path(item["original_name"]).stem])
    seen: set[tuple[str, str, str]] = set()
    ordinals = set()
    role_formats = Counter((item["role"], item["format"]) for item in eligible)
    for item in sorted(eligible, key=lambda item: item["ordinal"]):
        role, fmt = item["role"], item["format"]
        content = item["sha256"]
        if version_dir is not None and fmt == "hwpx" and role_formats[role, fmt] > 1:
            try:
                content = _rendition_content(_attachment_path(version_dir, item), item)
            except RuntimeError:
                pass
        signature = role, fmt, content
        if signature not in seen:
            ordinals.add(item["ordinal"])
            seen.add(signature)
    return [item for item in eligible if item["ordinal"] in ordinals]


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
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Criteria blocks, and the other annex sections that follow a '[별지 N]' marker (title, body)."""
    lines = normalize_punctuation(text).split("\n")
    keep_wrap_spacing = keep_wrap_spacing and not isinstance(text, ExtractedText)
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
                        if not (open_paren or continuation.startswith("(")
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
                       "title": title, "body_lines": displaced, "start": i}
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
                 "class_header": block["class_header"], "title": restored_title, "body": body}
        if include_matching_title and title != restored_title:
            entry["matching_title"] = title
        result.append(entry)
        owners.append((block["start"], entry))
    other_sections = []
    for start, lines in sections:
        section = _annex_section(lines)
        owners.append((start, section))
        if section:
            other_sections.append(section)
    owners.sort(key=lambda item: item[0])
    starts = [start for start, _ in owners]
    for item in getattr(text, "tables", ()):
        index = bisect_right(starts, item.end - 1) - 1
        if index >= 0 and owners[index][1] is not None:
            owners[index][1].setdefault("tables", []).append(item.table)
    return result, other_sections


def _matrix_tables(table: dict) -> Iterator[dict]:
    if table.get("fallback"):
        return
    if table["shape"] == "matrix":
        yield table
    for cell in table["cells"]:
        for child in cell["nested"]:
            yield from _matrix_tables(child)


def _replace_flat_matrix(body: str, table: dict) -> str | None:
    chars = [(char, offset) for offset, char in enumerate(body) if not char.isspace() and char != "-"]
    compact = "".join(char for char, _ in chars)
    cells = sorted(table["cells"], key=lambda cell: (cell["row"], cell["col"]))
    if cells and re.sub(r"\s+", "", cells[0]["text"]) == "구분":
        cells = cells[1:]
    label = "".join(cell["text"] for cell in cells)
    target = re.sub(r"[\s-]+", "", label)
    start = compact.find(target)
    if not target or start < 0 or compact.find(target, start + 1) >= 0:
        return None
    first, last = chars[start][1], chars[start + len(target) - 1][1] + 1
    return body[:first] + _render_table_grid(table) + body[last:]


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


def _existing_annex_text(parsed: list[dict], page_text: str) -> tuple[list[dict], list[dict]]:
    entries, sections = split_annex(page_text, include_matching_title=True, keep_wrap_spacing=False)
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
        title = positioned["title"]
        entry["title"] = _source_product_spacing(entry["title"], title)
        if "matching_title" in entry:
            entry["matching_title"] = _source_product_spacing(entry["matching_title"], title)
        tables = positioned.get("tables", [])
        if not tables:
            continue
        entry.setdefault("tables", []).extend(tables)
        for table in tables:
            for matrix in _matrix_tables(table):
                body = _replace_flat_matrix(entry["body"], matrix)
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


def norm_title(class_no: str, title: str) -> str:
    """Item identity: the title before (품명, lowercased without spaces or middle dots.

    NFKC folds compatibility characters (Ⅷ→VIII, ㎍→μg) so spelling variants across notices stay one history.
    """
    head = re.split(r"\(품명", title)[0]
    return f"[{class_no}]" + re.sub(r"[\s·ㆍ]+", "", unicodedata.normalize("NFKC", head)).lower()


def _attachment_path(version_dir: Path, attachment: dict[str, Any]) -> Path:
    path = version_dir / attachment["stored_name"]
    if path.parent != version_dir or not path.is_file():
        raise RuntimeError(f"첨부파일 경로가 잘못되었거나 파일이 없습니다: {path}")
    hasher = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            hasher.update(chunk)
    digest = hasher.hexdigest()
    if digest != attachment["sha256"] or path.stat().st_size != attachment["size"]:
        raise RuntimeError(f"첨부파일 SHA-256 또는 크기가 일치하지 않습니다: {path}")
    return path


def _parse_version(version_dir: Path, meta: dict[str, Any]) -> dict[str, Any]:
    fingerprint = _fingerprint(meta)
    output_path = NORMALIZED / f"{meta['version']['행정규칙일련번호']}.json"
    cached_attachments: dict[int, dict] = {}
    selected = None
    cached_entries: dict[int, list[dict]] = defaultdict(list)
    if output_path.exists():
        try:
            existing = json.loads(output_path.read_text(encoding="utf-8"))
            if (existing.get("complete") is True and existing.get("schema_version") == _SCHEMA_VERSION
                    and existing.get("input_fingerprint") == fingerprint
                    and existing.get("parser_version") == PARSER_VERSION
                    and isinstance(existing.get("attachments"), list)
                    and isinstance(existing.get("entries"), list)):
                if all(item.get("parser_status") in ("complete", "not_selected") for item in existing["attachments"]):
                    return existing
                cached_attachments = {item["ordinal"]: item for item in existing["attachments"]
                                      if item.get("parser_status") == "complete"}
                for entry in existing["entries"]:
                    cached_entries[entry["attachment_ordinal"]].append(entry)
                selected = {item["ordinal"] for item in existing["attachments"] if item["selected"]}
        except (OSError, json.JSONDecodeError, AttributeError, KeyError, TypeError):
            cached_attachments.clear()
            cached_entries.clear()

    if selected is None:
        selected = {item["ordinal"] for item in select_renditions(meta["attachments"], version_dir)}
    output_attachments: list[dict[str, Any]] = []
    entries: list[dict[str, Any]] = []
    for attachment in sorted(meta["attachments"], key=lambda item: item["ordinal"]):
        record = dict(attachment)
        record.update({"parser_version": PARSER_VERSION, "selected": attachment["ordinal"] in selected,
                       "parser_status": "not_selected"})
        if attachment["ordinal"] not in selected:
            output_attachments.append(record)
            continue
        try:
            path = _attachment_path(version_dir, attachment)
            previous = cached_attachments.get(attachment["ordinal"])
            if (previous and previous.get("sha256") == attachment["sha256"]
                    and previous.get("parser_version") == PARSER_VERSION
                    and all(entry.get("attachment_sha256") == attachment["sha256"]
                            for entry in cached_entries[attachment["ordinal"]])):
                output_attachments.append(previous)
                entries.extend(cached_entries[attachment["ordinal"]])
                continue
            text = extract_document(path, attachment["format"], annex=attachment["role"] == "annex")
            if not text.strip():
                raise ExtractionError("문서에서 텍스트를 추출하지 못했습니다")
            record["parser_status"] = "complete"
            if attachment["role"] == "annex":
                parsed, sections = split_annex(text, include_matching_title=True)
                if page_text := getattr(text, "page_text", ""):
                    parsed, old_sections = _existing_annex_text(parsed, normalize_punctuation(page_text))
                    for section in sections:
                        if not section.get("tables"):
                            continue
                        previous = next((item for item in old_sections if item["title"] == section["title"]), None)
                        if previous is None:
                            old_sections.append(section)
                        else:
                            previous["tables"] = section["tables"]
                    sections = old_sections
                placements = getattr(text, "tables", ())
                if placements:
                    attached = {table["index"] for entry in [*parsed, *sections] for table in entry.get("tables", ())}
                    record["table_count"] = len(placements)
                    record["unattached_tables"] = [
                        item.table for item in placements if item.table["index"] not in attached
                    ]
                if not parsed:
                    raise ExtractionError("별지에서 유효한 기준 블록을 찾지 못했습니다")
                row_counts: Counter[tuple[str, str]] = Counter()
                for block in parsed:
                    key = norm_title(block["class_no"], block["title"])
                    identity = _PUBLISHED_IDENTITIES.get((attachment["sha256"], key), key)
                    block_key = identity, block["action"]
                    row_counts[block_key] += 1
                    row = row_counts[block_key]
                    entries.append({**block, "attachment_ordinal": attachment["ordinal"],
                                    "attachment_sha256": attachment["sha256"], "block_identity": identity,
                                    **({"row_ordinal": row} if row > 1 else {})})
                # Non-criteria annexes are kept as documents, like notices and Q&A files.
                for number, section in enumerate(sections, 1):
                    entries.append({"action": "annex", "class_no": "", "class_header": "",
                                    "title": section["title"], "body": section["body"],
                                    "attachment_ordinal": attachment["ordinal"], "attachment_sha256": attachment["sha256"],
                                    "block_identity": f"__annex__{attachment['sha256']}__{number}",
                                    **({"tables": section["tables"]} if "tables" in section else {})})
            else:
                identity = f"__{attachment['role']}__{attachment['sha256']}"
                entries.append({"action": attachment["role"], "class_no": "", "class_header": "",
                                "title": attachment["original_name"], "body": text,
                                "attachment_ordinal": attachment["ordinal"], "attachment_sha256": attachment["sha256"],
                                "block_identity": identity})
        except (ExtractionError, RuntimeError) as exc:
            record["parser_status"] = "failed"
            record["parser_error"] = str(exc)
            if attachment["role"] in _REQUIRED_ROLES:
                raise RuntimeError(f"필수 {attachment['role']} 파일을 파싱하지 못했습니다: {version_dir.name}/{attachment['stored_name']}: {exc}") from exc
        output_attachments.append(record)
    normalized = {"schema_version": _SCHEMA_VERSION, "complete": True, "input_fingerprint": fingerprint,
                  "parser_version": PARSER_VERSION, "version": meta["version"],
                  "attachments": output_attachments, "entries": entries}
    NORMALIZED.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile("wb", dir=NORMALIZED, prefix=".normalized-",
                                     suffix=".tmp", delete=False) as tmp:
        tmp.write(_canonical(normalized) + b"\n")
        temp_name = tmp.name
    os.replace(temp_name, output_path)
    return normalized


def _rebuild_database(documents: list[dict[str, Any]]) -> tuple[int, int]:
    tmp = DB_PATH.with_name(DB_PATH.name + ".tmp")
    if tmp.exists():
        tmp.unlink()
    con = sqlite3.connect(tmp)
    try:
        con.execute("PRAGMA foreign_keys = ON")
        con.executescript("""
        CREATE TABLE versions(
          ver_id INTEGER PRIMARY KEY, 효력일 TEXT NOT NULL CHECK(length(효력일) = 8),
          발령번호 TEXT NOT NULL, 발령일자 TEXT NOT NULL, 일련번호 TEXT NOT NULL UNIQUE,
          행정규칙명 TEXT NOT NULL);
        CREATE TABLE attachments(
          attachment_id INTEGER PRIMARY KEY, ver_id INTEGER NOT NULL REFERENCES versions(ver_id),
          ordinal INTEGER NOT NULL, source_url TEXT NOT NULL CHECK(instr(lower(source_url), 'law_oc') = 0),
          original_name TEXT NOT NULL, stored_name TEXT NOT NULL, format TEXT NOT NULL CHECK(format IN ('hwpx','hwp','pdf')),
          role TEXT NOT NULL CHECK(role IN ('annex','notice','qa','transition','reason','comparison','other')),
          size INTEGER NOT NULL CHECK(size >= 0), sha256 TEXT NOT NULL CHECK(length(sha256) = 64),
          parser_version TEXT NOT NULL, parser_status TEXT NOT NULL CHECK(parser_status IN ('complete','failed','not_selected')),
          UNIQUE(ver_id, ordinal));
        CREATE TABLE entries(
          id INTEGER PRIMARY KEY, ver_id INTEGER NOT NULL REFERENCES versions(ver_id),
          attachment_id INTEGER NOT NULL REFERENCES attachments(attachment_id), action TEXT NOT NULL,
          class_no TEXT NOT NULL, class_header TEXT NOT NULL, title TEXT NOT NULL CHECK(length(title) > 0),
          norm_key TEXT NOT NULL, body TEXT NOT NULL, block_identity TEXT NOT NULL,
          row_ordinal INTEGER NOT NULL DEFAULT 1 CHECK(row_ordinal >= 1),
          UNIQUE(ver_id, attachment_id, block_identity, action, row_ordinal));
        """)
        con.execute(FTS_TABLE_SQL)
        versions = entries = 0
        for document in sorted(documents, key=lambda item: item["version"]["행정규칙일련번호"]):
            version = document["version"]
            cur = con.execute("INSERT INTO versions(효력일,발령번호,발령일자,일련번호,행정규칙명) VALUES(?,?,?,?,?)",
                              (version["시행일자"], version["발령번호"], version["발령일자"],
                               version["행정규칙일련번호"], version["행정규칙명"]))
            ver_id = cur.lastrowid
            versions += 1
            attachment_ids: dict[int, int] = {}
            for attachment in document["attachments"]:
                cur = con.execute("INSERT INTO attachments(ver_id,ordinal,source_url,original_name,stored_name,format,role,size,sha256,parser_version,parser_status) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                                  (ver_id, attachment["ordinal"], attachment["source_url"], attachment["original_name"], attachment["stored_name"], attachment["format"], attachment["role"], attachment["size"], attachment["sha256"], attachment["parser_version"], attachment["parser_status"]))
                attachment_ids[attachment["ordinal"]] = cur.lastrowid
            for entry in document["entries"]:
                con.execute("INSERT INTO entries(ver_id,attachment_id,action,class_no,class_header,title,norm_key,body,block_identity,row_ordinal) VALUES(?,?,?,?,?,?,?,?,?,?)",
                            (ver_id, attachment_ids[entry["attachment_ordinal"]], entry["action"], entry["class_no"], entry["class_header"], entry["title"], norm_title(entry["class_no"], entry["title"]), entry["body"], entry["block_identity"], entry.get("row_ordinal", 1)))
                entries += 1
        con.execute("INSERT INTO fts(rowid,title,body) SELECT id,title,body FROM entries")
        con.commit()
    finally:
        con.close()
    os.replace(tmp, DB_PATH)
    return versions, entries


def main() -> None:
    from hira_drug_site import select_baselines

    documents = []
    for version_dir in sorted(RAW.iterdir()):
        meta_path = version_dir / "meta.json"
        if version_dir.is_dir() and meta_path.is_file():
            documents.append(_parse_version(version_dir, _validate_meta(meta_path)))
    select_baselines(documents, DATA)
    versions, entries = _rebuild_database(documents)
    print(f"버전={versions}개 항목={entries}개 → {DB_PATH}")


if __name__ == "__main__":
    main()
