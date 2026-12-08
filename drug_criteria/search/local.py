import re
import unicodedata
from dataclasses import dataclass

from drug_criteria.contracts.criteria_constants import ROLE_ORDER
from drug_criteria.contracts.lookup_scoring import LOOKUP_VERSION, unpack_terms
from drug_criteria.contracts.site_series import notice_heading
from drug_criteria.contracts.criterion_codes import code_key
from drug_criteria.search.query_shape import (
    collapse_search_whitespace, compact_name, criterion_matches_brand, korean_phrase, normalize_search_text,
    phrase_in, search_phrase,
)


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
    if any(phrase_in(field or "", phrase) for field in (record["title"], record.get("aliases"))):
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


MATCH_TIERS = ("exact_code", "exact_title_alias", "whole_phrase", "related", "semantic")
TIER_LABELS = {"semantic": "유사 기준"}
LOOKUP_LIMIT = 10
SIMILAR_NOTE = "입력한 문구가 그대로 들어 있지 않지만 관련 있을 수 있는 기준입니다."
LOOKUP_ORDER = ("score", "date", "target")
_LOOKUP_WORD = re.compile(r"[a-z][가-힣]+|[가-힣]+|[a-z0-9]+")
_LOOKUP_DATE = re.compile(r"(?:[0-9]{8})?")
_LOOKUP_DIGEST = re.compile(r"[0-9a-f]{64}")


@dataclass(frozen=True)
class Candidates:
    codes: tuple[str, ...] = ()
    relations: tuple[str, ...] = ()
    semantic: tuple[str, ...] = ()


@dataclass(frozen=True)
class CriterionGroup:
    tier: str
    records: list[dict]


def lookup_words(text: str) -> list[str]:
    return _LOOKUP_WORD.findall(unicodedata.normalize("NFKC", text).lower())


def alias_names(record: dict) -> list[str]:
    return [name for name in (normalize_search_text(part) for part in re.split(r"[\n,]", record.get("aliases") or ""))
            if name]


def exact_title_or_alias(record: dict, phrase: str) -> bool:
    return any(name == phrase or (korean_phrase(phrase) and compact_name(name) == compact_name(phrase))
               for name in (normalize_search_text(record["title"]), *alias_names(record)))


def _index_list(value: object, size: int) -> bool:
    return isinstance(value, list) and all(type(index) is int and 0 <= index < size for index in value)


def _counts(value: object, names: tuple[str, ...]) -> bool:
    return (isinstance(value, dict) and set(value) == set(names)
            and all(type(value[name]) is int and value[name] > 0 for name in names))


def _strings(value: object) -> bool:
    return isinstance(value, list) and all(isinstance(part, str) and part for part in value)


def _forms(value: object) -> bool:
    return isinstance(value, dict) and all(
        isinstance(rule, dict) and set(rule) == {"query", "title", "brand_suffix"} and _strings(rule["query"])
        and rule["query"] and _strings(rule["title"]) and _strings(rule["brand_suffix"])
        for rule in value.values())


def _scoring(value: object) -> bool:
    if not isinstance(value, dict) or set(value) != {"aliases", "classes", "forms", "order", "terms"}:
        return False
    terms = value["terms"]
    counted = ("expand_length", "offset", "scale", "words")
    return (_counts(value["aliases"], ("exact", "prefix", "prefix_length", "scale", "targets"))
            and _forms(value["forms"])
            and isinstance(value["classes"], dict) and set(value["classes"]) == {"ignored", "particles", "words"}
            and all(_strings(value["classes"][name]) for name in ("ignored", "particles", "words"))
            and value["order"] == list(LOOKUP_ORDER)
            and isinstance(terms, dict) and set(terms) == {"bigrams", "coverage", *counted}
            and type(terms["bigrams"]) is bool
            and _counts({key: terms[key] for key in counted}, counted)
            and isinstance(terms["coverage"], list) and len(terms["coverage"]) == 2
            and all(type(part) is int and part > 0 for part in terms["coverage"]))


def checked_lookup(lookup: object) -> dict:
    message = "유사 기준 자료 형식을 확인할 수 없습니다."
    if (not isinstance(lookup, dict) or lookup.get("version") != LOOKUP_VERSION
            or not isinstance(lookup.get("targets"), list)):
        raise ValueError(message)
    if isinstance(lookup.get("terms"), list):
        lookup = {**lookup, "terms": unpack_terms(lookup["terms"])}
    size = len(lookup["targets"])
    valid = (
        all(isinstance(target, list) and len(target) == 2 and isinstance(target[0], str)
            and isinstance(target[1], str) and _LOOKUP_DATE.fullmatch(target[1]) for target in lookup["targets"])
        and isinstance(lookup.get("index_sha256"), str) and _LOOKUP_DIGEST.fullmatch(lookup["index_sha256"])
        and _scoring(lookup.get("scoring"))
        and all(isinstance(lookup.get(name), dict) and all(_index_list(value, size) for value in lookup[name].values())
                for name in ("codes", "relations", "aliases"))
        and all(isinstance(lookup.get(name), dict)
                and all(isinstance(entry, list) and len(entry) == 2 and type(entry[0]) is int and entry[0] > 0
                        and _index_list(entry[1], size) for entry in lookup[name].values())
                for name in ("terms", "title_terms"))
        and isinstance(lookup.get("forms"), dict) and set(lookup["forms"]) <= set(lookup["scoring"]["forms"])
        and all(_index_list(value, size) for value in lookup["forms"].values())
        and _index_list(lookup.get("formless"), size)
        and _strings(lookup.get("generic"))
    )
    if not valid:
        raise ValueError(message)
    return lookup


def _ranked(lookup: dict, scores: dict[int, tuple[int, ...]]) -> list[tuple[int, tuple[int, ...]]]:
    by_index = sorted(scores.items())
    by_date = sorted(by_index, key=lambda entry: lookup["targets"][entry[0]][1], reverse=True)
    return sorted(by_date, key=lambda entry: entry[1], reverse=True)


def alias_scores(lookup: dict, words: list[str]) -> list[tuple[int, tuple[int, ...]]]:
    rule = lookup["scoring"]["aliases"]
    prefixes = [word for word in words if re.fullmatch(r"[가-힣]+", word) and len(word) >= rule["prefix_length"]]
    scores: dict[int, tuple[int, ...]] = {}
    for alias, targets in lookup["aliases"].items():
        if not targets or len(targets) > rule["targets"]:
            continue
        parts = alias.split(" ")
        exact = any(words[i:i + len(parts)] == parts for i in range(len(words)))
        prefix = not exact and len(parts) == 1 and any(parts[0].startswith(word) for word in prefixes)
        if not exact and not prefix:
            continue
        score = rule["exact" if exact else "prefix"] * rule["scale"] // len(targets)
        for target in targets:
            scores[target] = max(scores.get(target, (0,)), (score,))
    return _ranked(lookup, scores)


def form_bases(scoring: dict, word: str) -> set[str]:
    return {word} | {word[:-len(particle)] for particle in scoring["classes"]["particles"]
                     if word.endswith(particle) and len(word) > len(particle)}


def query_forms(scoring: dict, words: list[str]) -> tuple[set[str], set[str]]:
    forms, form_words = set(), set()
    for word in words:
        bases = form_bases(scoring, word)
        for name, rule in scoring["forms"].items():
            if bases & set(rule["query"]):
                forms.add(name)
                form_words.add(word)
    return forms, form_words


def class_stem(scoring: dict, word: str) -> str:
    rule = scoring["classes"]
    names = {*rule["words"], *rule["ignored"]}
    if word in names:
        return word
    for particle in rule["particles"]:
        if word.endswith(particle) and word[:-len(particle)] in names:
            return word[:-len(particle)]
    return word


def class_word(scoring: dict, word: str) -> bool:
    return word in scoring["classes"]["words"]


def _expanded(lookup: dict, word: str) -> list[str] | None:
    rule = lookup["scoring"]["terms"]
    if not re.search(r"[가-힣]", word) or len(word) < rule["expand_length"]:
        return []
    if any(word in generic for generic in lookup["generic"]):
        return None
    return sorted(term for term in lookup["terms"] if " " not in term and word in term)


def term_scores(lookup: dict, words: list[str]) -> list[tuple[int, tuple[int, ...]]]:
    rule = lookup["scoring"]["terms"]
    terms = lookup["terms"]
    forms, form_words = query_forms(lookup["scoring"], words)
    ignored = set(lookup["scoring"]["classes"]["ignored"])
    words = [stem for stem in (class_stem(lookup["scoring"], word) for word in words if word not in form_words)
             if stem not in ignored]
    unique = list(dict.fromkeys(words))
    bigrams = [f"{first} {second}" for first, second in zip(words, words[1:])] if rule["bigrams"] else []
    total = 0
    scores: dict[int, int] = {}
    evidence: dict[int, int] = {}
    required: list[set[int]] = []
    for key in dict.fromkeys([*unique, *bigrams]):
        if key in terms:
            sources = [key]
        elif " " in key or key in lookup["title_terms"]:
            continue
        else:
            sources = _expanded(lookup, key)
            if sources == [] and class_word(lookup["scoring"], key):
                return []
            if not sources:
                continue
        best: dict[int, int] = {}
        for source in sources:
            weight, posting = terms[source]
            for position, target in enumerate(posting):
                best[target] = max(best.get(target, 0), weight * rule["scale"] // (rule["offset"] + position))
        for target, score in best.items():
            scores[target] = scores.get(target, 0) + score
        if " " not in key:
            weight = min(terms[source][0] for source in sources)
            total += weight
            for target in best:
                evidence[target] = evidence.get(target, 0) + weight
            if class_word(lookup["scoring"], key):
                required.append(set(best))
    needed, of = rule["coverage"]
    passing = {target: score for target, score in scores.items()
               if total and evidence.get(target, 0) * of >= total * needed
               and all(target in shown for shown in required)}
    for word in unique:
        if word in lookup["title_terms"]:
            weight, targets = lookup["title_terms"][word]
            for target in targets:
                if target in passing:
                    passing[target] += weight * rule["scale"] // rule["offset"]
    shown = {target: set() for target in passing}
    for name, targets in lookup["forms"].items():
        for target in targets:
            if target in shown:
                shown[target].add(name)
    formless = set(lookup["formless"])
    ranked = {target: (int(bool(shown[target] & forms)), score) for target, score in passing.items()
              if not forms or shown[target] & forms or target in formless}
    return _ranked(lookup, ranked)


def lookup_candidates(lookup: dict | None, phrase: str, exact_codes=()) -> Candidates:
    if not phrase:
        return Candidates()
    if not lookup:
        return Candidates(codes=tuple(sorted(exact_codes)))
    words = lookup_words(phrase)[:lookup["scoring"]["terms"]["words"]]

    def keys(indexes):
        return tuple(lookup["targets"][index][0] for index in indexes)

    ranked = [target for target, _ in (*alias_scores(lookup, words), *term_scores(lookup, words))]
    legacy_codes = keys(lookup["codes"].get(code_key(phrase) or phrase, ()))
    return Candidates(
        codes=tuple(sorted(set(exact_codes).union(legacy_codes))),
        relations=keys(lookup["relations"].get(phrase, ())),
        semantic=tuple(dict.fromkeys(keys(ranked))),
    )


def rank_criteria(records: list[dict], phrase: str = "", candidates: Candidates = Candidates(),
                  records_of=lambda key: [], *, brand=None) -> list[CriterionGroup]:
    groups: dict[str, list[dict]] = {}
    for record in records:
        groups.setdefault(record["key"], []).append(record)
    direct = set(groups)
    for key in (*candidates.codes, *candidates.relations):
        if key not in groups and (items := records_of(key)):
            groups[key] = list(items)

    def tier(key: str, items: list[dict]) -> str:
        if key in candidates.codes:
            return "exact_code"
        if key not in direct:
            return "related"
        if brand:
            return "exact_title_alias" if criterion_matches_brand(items[0], brand) else "whole_phrase"
        return "exact_title_alias" if any(exact_title_or_alias(record, phrase) for record in items) else "whole_phrase"

    ranked = []
    for key, items in groups.items():
        items = sort_newest_first(items)
        level = tier(key, items)
        weight = max(criterion_rank(record, phrase) for record in items) if level == "whole_phrase" and phrase else 0
        ranked.append((level, weight, items))
    ranked.sort(key=lambda entry: (entry[2][0]["effective_date"], entry[2][0]["sequence"]), reverse=True)
    ranked.sort(key=lambda entry: (MATCH_TIERS.index(entry[0]), -entry[1]))
    ordered = [CriterionGroup(level, items) for level, _, items in ranked]
    similar = []
    for key in candidates.semantic:
        if len(similar) >= LOOKUP_LIMIT:
            break
        if key in groups or not (items := records_of(key)):
            continue
        groups[key] = items
        similar.append(CriterionGroup("semantic", sort_newest_first(items)))
    return [*ordered, *similar]


def group_criteria(records: list[dict], phrase: str = "") -> list[list[dict]]:
    return [group.records for group in rank_criteria(records, phrase)]


def group_documents(records: list[dict]) -> list[list[dict]]:
    """문서 레코드를 행정규칙 일련번호(개정 회차)별로 묶어 개정은 최신 순으로, 그 안에서는 역할 순위·첨부 순번으로 정렬한다."""
    groups: dict[str, list[dict]] = {}
    for record in records:
        groups.setdefault(record["sequence"], []).append(record)
    ordered = [sorted(items, key=lambda record: (role_rank(record["role"]), record["ordinal"])) for items in groups.values()]
    ordered.sort(key=lambda items: (items[0]["effective_date"], items[0]["sequence"]), reverse=True)
    return ordered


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
    return (any(phrase in normalize_search_text(field) for field in phrase_fields(record))
            or any(phrase_in(name, phrase) for name in (record["title"], record.get("aliases") or "")))


def query(terms: list[str], records: list[dict] | None = None) -> list[dict]:
    phrase = search_phrase(terms)
    if not phrase:
        return []
    if records is None:
        from drug_criteria.storage.search_records import search_records

        records = search_records().records
    return [record for record in records if matches(record, phrase)]
