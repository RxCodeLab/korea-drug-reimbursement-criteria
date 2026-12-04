from __future__ import annotations

import re
from collections import defaultdict
from typing import Iterator

from drug_criteria.contracts.criteria_constants import RE_PUMMYEONG


RE_CLASS_HEADER = re.compile(r"^\[(\d{3}|일반원칙)\]\s*(\S.*)$")
RE_ITEM_NO = re.compile(r"^\[(\d{3}|일반원칙)\]$")
RE_DOSAGE_FORM = re.compile(r"^(?:복합)?(?:경구|주사|흡입|외용)제$")
RE_NUMBERED_CONDITION = re.compile(r"^\d+[.)]")
RE_PAGE_NUMBER = re.compile(r"^-\s*\d+\s*-$")
RE_BODY_START = re.compile(r"^(허가사항|식품의약품안전처장|각\s*약제|동\s*약제|약값|아래와|[○※●□■-]\s*\S)")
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
GENERAL_TITLE_LINE_MAX = 12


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
