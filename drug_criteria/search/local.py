import re
import unicodedata

from drug_criteria.contracts.criteria_constants import ROLE_ORDER
from drug_criteria.contracts.site_series import notice_heading


_SEARCH_WHITESPACE = re.compile(r"[\t\n\v\f\r \u00a0\u1680\u2000-\u200a\u2028\u2029\u202f\u205f\u3000\ufeff]+")
_CLASS_NUMBER = re.compile(r"^\[[0-9]+\] *")
_PARAGRAPH_NUMBER = r"(?:[（(]?[0-9]{1,2}[.)．）]|[①-⑳]) *"
_SUBSECTION_NUMBER = r"[가나다라마바사아자차카타파하][.)．）] *"
_SCOPE_HEADING = re.compile(
    r"^(?:" + _PARAGRAPH_NUMBER + r")?(?:약(?:효분류|제)의? +(?:적용 +)?범위|적용 +범위)"
    r"(?=$|[ :：.．○●◦•·–—-])[ :：.．]*"
)
_SCOPE_OPENING = re.compile(r"^(?:[○●◦•·–—-] *)*가[.)．）] *(?:항암요법제 사용 관련 *)?")
_SCOPE_END = re.compile(r" +(?:(?:" + _PARAGRAPH_NUMBER + r")(?=[가-힣])|" + _SUBSECTION_NUMBER + r")")
_SCOPE_BULLET = re.compile(r"[○●◦•]")
_SCOPE_CLASS = re.compile(r"(?:^|[ ,，;；/、.．])\[?([0-9]{3})\]? *(?=[가-힣])")
_SCOPE_NAME_END = re.compile(r"[(（,，;；/、.．:：]")
_SCOPE_PARENTHESES = re.compile(r"[（(][0-9]{1,2}[)）]|[()（）]")
_SCOPE_STATEMENT = re.compile(
    r"^(?:" + _PARAGRAPH_NUMBER + r")?[^.!?:：]*?환자에게[,， ]*투여하는 +"
    r"([가-힣]+(?: [가-힣]+)*?제)(?:은|는)[ ,，:：]*허가사항 범위"
)

_ROLE_RANK = {role: rank for rank, role in enumerate(ROLE_ORDER)}


def role_rank(role: str) -> int:
    return _ROLE_RANK.get(role, len(ROLE_ORDER))


def date_label(effective_date: str) -> str:
    return f"{effective_date[:4]}-{effective_date[4:6]}-{effective_date[6:8]}" if effective_date else ""


def sort_newest_first(records: list[dict]) -> list[dict]:
    return sorted(records, key=lambda record: (record["effective_date"], record["sequence"]), reverse=True)


def _without_scope_parentheses(text: str) -> str:
    parts = []
    depth = 0
    start = 0
    for token in _SCOPE_PARENTHESES.finditer(text):
        if token[0] in ("(", "（"):
            if depth == 0:
                parts.extend((text[start:token.start()], ","))
            depth += 1
        elif token[0] in (")", "）") and depth:
            depth -= 1
            start = token.end()
    if depth == 0:
        parts.append(text[start:])
    return "".join(parts)


def _scope_class_names(section: str) -> list[str]:
    section = _SCOPE_OPENING.sub("", section, count=1)
    section = _SCOPE_END.split(_without_scope_parentheses(section), maxsplit=1)[0]
    names = []
    for part in _SCOPE_BULLET.split(section.lstrip("○●◦• ")):
        part = part.strip()
        entries = list(_SCOPE_CLASS.finditer(part))
        if not entries or entries[0].start() != 0:
            break
        ends = [entry.start() for entry in entries[1:]] + [len(part)]
        for entry, end in zip(entries, ends, strict=True):
            name = _SCOPE_NAME_END.split(part[entry.end():end], maxsplit=1)[0].strip()
            if name:
                names.append(name)
    return names


def criterion_rank(record: dict, phrase: str) -> int:
    if any(phrase in normalize_search_text(field or "") for field in (record["title"], record.get("aliases"))):
        return 3
    class_name = _CLASS_NUMBER.sub("", normalize_search_text(record.get("class_header") or ""))
    if phrase in class_name or phrase in normalize_search_text(_class_display(record)):
        return 2
    if class_name.startswith("[일반원칙]"):
        text = normalize_search_text(record.get("body") or "")
        heading = _SCOPE_HEADING.match(text)
        if heading:
            return 2 if any(phrase in name for name in _scope_class_names(text[heading.end():])) else 0
        statement = _SCOPE_STATEMENT.match(text)
        if statement and phrase in statement[1]:
            return 1
    return 0


def group_criteria(records: list[dict], phrase: str = "") -> list[list[dict]]:
    groups: dict[str, list[dict]] = {}
    for record in records:
        groups.setdefault(record["key"], []).append(record)
    ordered = [sort_newest_first(items) for items in groups.values()]
    ordered.sort(key=lambda items: (
        max(criterion_rank(record, phrase) for record in items) if phrase else 0,
        items[0]["effective_date"],
        items[0]["sequence"],
    ), reverse=True)
    return ordered


def group_documents(records: list[dict]) -> list[list[dict]]:
    """문서 레코드를 행정규칙 일련번호(개정 회차)별로 묶어 개정은 최신 순으로, 그 안에서는 역할 순위·첨부 순번으로 정렬한다."""
    groups: dict[str, list[dict]] = {}
    for record in records:
        groups.setdefault(record["sequence"], []).append(record)
    ordered = [sorted(items, key=lambda record: (role_rank(record["role"]), record["ordinal"])) for items in groups.values()]
    ordered.sort(key=lambda items: (items[0]["effective_date"], items[0]["sequence"]), reverse=True)
    return ordered


def collapse_search_whitespace(text: str) -> str:
    return _SEARCH_WHITESPACE.sub(" ", text).strip(" ")


def normalize_search_text(text: str) -> str:
    return collapse_search_whitespace(text.lower())


def search_phrase(terms: list[str]) -> str:
    phrase = normalize_search_text(" ".join(terms))
    return phrase if any(unicodedata.category(char)[0] in "LN" for char in phrase) else ""


def _class_display(record: dict) -> str:
    display = record.get("classDisplay")
    return display if isinstance(display, str) else ""


def phrase_fields(record: dict) -> tuple[str, ...]:
    baseline_date = record.get("baseline_date") or ""
    return (
        record["title"], record["body"], record.get("class_header") or "", date_label(record["effective_date"]),
        record["effective_date"], notice_heading(record), record.get("aliases") or "", record.get("series_label") or "",
        baseline_date, date_label(baseline_date), _class_display(record),
    )


def matches(record: dict, phrase: str) -> bool:
    return any(phrase in normalize_search_text(field) for field in phrase_fields(record))


def query(terms: list[str], records: list[dict] | None = None) -> list[dict]:
    phrase = search_phrase(terms)
    if not phrase:
        return []
    if records is None:
        from drug_criteria.storage.search_records import search_records

        records = search_records().records
    return [record for record in records if matches(record, phrase)]
