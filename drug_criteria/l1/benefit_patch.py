import re
from functools import lru_cache

from drug_criteria.l1.benefit_records import key_text
from drug_criteria.parsing.benefit import OMISSION, compact


LABEL = r"(?:[0-9]+|[가-힣A-Za-z])[.)]"


RANGE = re.compile(rf"^[ \t]*({LABEL})\s*~\s*({LABEL})\s*$")


CLAUSE = re.compile(rf"(?m)^[ \t]*({LABEL})(?=[ \t\n]|$)")


CLAUSE_LEVEL = {(True, "."): 1, (False, "."): 2, (True, ")"): 3, (False, ")"): 4}


BODY_LAYOUT = re.compile(r"(?m)^\s*[-–―？?]+\s*다\s*음\s*[-–―？?]+\s*$")


@lru_cache(maxsize=8192)
def body_key(text):
    return key_text(BODY_LAYOUT.sub("\n- 다음 -\n", text))


def clauses(text):
    levels = {}
    for match in CLAUSE.finditer(text):
        label = match[1]
        level = CLAUSE_LEVEL[label[:-1].isdigit(), label[-1]]
        levels = {depth: value for depth, value in levels.items() if depth < level}
        levels[level] = label
        yield match, tuple(levels.values()), level


def omission_slots(text):
    slots = []
    for marker in OMISSION.finditer(text):
        before = text[:marker.start()]
        line = before.rsplit("\n", 1)[-1]
        range_label = RANGE.fullmatch(line)
        matches = list(clauses(before))
        if range_label:
            start = before.rfind("\n") + 1
            labels = range_label.groups()
        else:
            start = marker.start()
            labels = matches[-1][1] if matches else ()
        slots.append((start, marker.end(), labels))
    return slots


def template_chunks(text, slots):
    bounds = zip([0, *(end for _, end, _ in slots)],
                 [*(start for start, _, _ in slots), len(text)])
    return [body_key(text[begin:end]) for begin, end in bounds]


def align_trailing_range(full_text, slots, prefix):
    path, bounds = (slot[2] for slot in slots)
    if not path or len(bounds) != 2 or not (number := re.fullmatch(r"([0-9]+)([.)])", bounds[0])):
        return None
    nodes = list(clauses(full_text))
    for index, (match, labels, level) in enumerate(nodes):
        if labels == path and body_key(full_text[:match.end()]) == prefix:
            break
    else:
        return None
    following = nodes[index + 1:]
    boundary = next((node for node in following if node[2] <= level), None)
    if boundary is None:
        return None
    start, range_path, range_level = boundary
    siblings = [labels for _, labels, depth in following if depth <= range_level]
    if len(siblings) < 2 or siblings[-1][-1] != bounds[1] or any(
            labels != (*range_path[:-1], f"{value}{number[2]}")
            for value, labels in enumerate(siblings, int(number[1]))):
        return None
    omitted = full_text[match.end():start.start()].strip()
    return [omitted, full_text[start.start():].strip()] if omitted else None


@lru_cache(maxsize=2048)
def align_omissions(template, full_text):
    """Find omitted spans only when all visible anchors have a unique ordered placement."""
    if not full_text or OMISSION.search(full_text):
        return None
    slots = omission_slots(template)
    if not slots:
        return [] if body_key(template) == body_key(full_text) else None
    chunks = template_chunks(template, slots)
    full_text = BODY_LAYOUT.sub("\n- 다음 -\n", full_text)
    if len(slots) == 2 and not any(chunks[1:]):
        return align_trailing_range(full_text, slots, chunks[0])
    positions = [m.start() for m in re.finditer(r"\S", full_text)]
    compact_full = "".join(key_text(full_text[pos]) for pos in positions)

    offsets = [pos for pos in positions for _ in key_text(full_text[pos])] + [len(full_text)]
    if not compact_full.startswith(chunks[0]) or not compact_full.endswith(chunks[-1]):
        return None
    cursor = len(chunks[0])
    limit = len(compact_full) - len(chunks[-1])
    spans = []
    for chunk in chunks[1:-1]:
        boundary = compact_full.find(chunk, cursor + 1, limit)
        if not chunk or boundary < 0 or compact_full.find(chunk, boundary + 1, limit) >= 0:
            return None
        spans.append((cursor, boundary))
        cursor = boundary + len(chunk)
    spans.append((cursor, limit))
    if any(begin >= end or offsets[begin] == offsets[end] for begin, end in spans):
        return None
    return [full_text[offsets[begin]:offsets[end - 1] + 1] for begin, end in spans]


def fill_numbered_clauses(new, slots, prior):
    """Use full old cells for individually labelled, wholly omitted clauses."""
    prior_clauses = list(clauses(prior))
    result = new
    for start, end, path in reversed(slots):
        prefix = new[:start].rsplit("\n", 1)[-1]
        suffix = new[end:].split("\n", 1)[0]
        if not path or prefix.strip() != path[-1] or suffix.strip():
            return None
        matches = [index for index, (_, labels, _) in enumerate(prior_clauses) if labels == path]
        if len(matches) != 1:
            return None
        index = matches[0]
        match, _, level = prior_clauses[index]
        boundary = next((other.start() for other, _, depth in prior_clauses[index + 1:] if depth <= level),
                        len(prior))
        result = result[:start] + prior[match.end():boundary].strip() + result[end:]
    return result if align_omissions(new, result) is not None else None


def apply_clause_patch(old, new, prior):
    new_slots = omission_slots(new)
    if not new_slots:
        return new
    if not prior:
        return None
    if OMISSION.fullmatch(new.strip()):
        return prior if align_omissions(old, prior) is not None else None
    old_slots = omission_slots(old)
    if not old_slots:
        if align_omissions(old, prior) is None:
            return None
        if align_omissions(new, prior) is not None:
            return prior
        return fill_numbered_clauses(new, new_slots, prior)
    if [slot[2] for slot in old_slots] != [slot[2] for slot in new_slots]:
        return None
    retained = align_omissions(old, prior)
    if retained is None:
        return None

    old_chunks = template_chunks(old, old_slots)
    new_chunks = template_chunks(new, new_slots)
    for index, (_, _, label) in enumerate(new_slots):
        if not label and old_chunks[index:index + 2] != new_chunks[index:index + 2]:
            return None
    result = new
    for (start, end, _), text in reversed(list(zip(new_slots, retained))):
        if start and new[start - 1].isalnum():
            text = " " + text
        result = result[:start] + text + result[end:]
    return result if align_omissions(new, result) is not None else None


def corroborates_successor(entry, previous, following):
    old, new = entry["old_text"], entry["new_text"]
    before = previous["text"]
    after = following["old_text"]
    patch = apply_clause_patch(old, new, before)
    if patch is not None:
        return body_key(patch) == body_key(after)
    if (entry["source"]["notice_no"], previous["source"]["notice_no"], following["source"]["notice_no"]
            ) != ("2024-159", "2021-266", "2026-234"):
        return False

    old_reference = "다277수술중근적외선인도시아닌그린비디오혈관조영술"
    new_reference = old_reference.replace("다277", "다277가", 1)
    baseline = body_key(before).replace("수기료는‘", "").replace("인정함-다음-", "인정함.-다음-")
    return (old_reference in body_key(old) and new_reference in body_key(new)
            and baseline.replace(old_reference, new_reference, 1) == body_key(after))


ANNEX_OMISSION = re.compile(
    r"(?:(?:\(\d+\)|[가-힣0-9]+[.)])\s*~\s*(?:\(\d+\)|[가-힣0-9]+[.)])\s*)?"
    rf"(?:{OMISSION.pattern}|<현\s*행\s*으\s*로\s*유\s*지>)")


def annex_matches(template, text):
    if not text or ANNEX_OMISSION.search(text):
        return False
    chunks = [body_key(chunk) for chunk in ANNEX_OMISSION.split(template)]
    full = body_key(text)
    if len(chunks) == 1:
        return bool(full and full == chunks[0])
    if not any(re.search(r"[가-힣A-Za-z]", chunk) for chunk in chunks):
        return False
    if not full.startswith(chunks[0]) or not full.endswith(chunks[-1]):
        return False
    cursor = len(chunks[0])
    limit = len(full) - len(chunks[-1])
    if cursor > limit:
        return False
    for chunk in chunks[1:-1]:
        if chunk:
            position = full.find(chunk, cursor, limit)
            if position < 0:
                return False
            cursor = position + len(chunk)
    return True


ANNEX_REMAINDER = re.compile(r"<이\s*하\s*(?:생\s*략|현\s*행\s*과\s*같\s*음)>")


INLINE_DELETION = re.compile(r"<삭\s*제>")


NESTED_TABLE = re.compile(r"(?m)^\[표\][ \t]*$")


ANNEX_CLAUSE_RANGE = re.compile(rf"(?m)^[ \t]*({LABEL})\s*~\s*({LABEL})\s*(?:{OMISSION.pattern})")


def nested_cells(table):
    return [[re.sub(r"(?<=[가-힣]),(?=[가-힣])", "", body_key(cell)) for cell in row.split(" | ")]
            for row in table.strip().splitlines()]


def remove_confirmed_deletions(old, new):
    if not INLINE_DELETION.search(new):
        return new
    for marker in reversed(list(INLINE_DELETION.finditer(new))):
        preceding = list(clauses(new[:marker.start()]))
        if not preceding:
            return None
        match, path, _ = preceding[-1]
        old_span = clause_span(old, path)
        new_span = clause_span(new, path)
        if old_span is None or new_span is None:
            return None


        begin = max(match.start(), new.rfind("\n", 0, marker.start()) + 1)
        end = new.find("\n", marker.end(), new_span[1])
        end = new_span[1] if end < 0 else end
        left, right = body_key(new[begin:marker.start()]), body_key(new[marker.end():end])
        if not left or not right or not re.search(re.escape(left) + r"\([^()<>]+\)" + re.escape(right),
                                                  body_key(old[slice(*old_span)])):
            return None
        new = new[:marker.start()] + new[marker.end():]
    return new


def operative_annex_matches(entry, text):
    new = remove_confirmed_deletions(entry["old_text"], entry["new_text"])
    if new is None or not text or ANNEX_REMAINDER.search(text) or INLINE_DELETION.search(text):
        return False


    expected, *expected_tables = NESTED_TABLE.split(new)
    actual, *actual_tables = NESTED_TABLE.split(text)
    if not expected_tables and actual_tables:

        return annex_matches(new, text)
    if len(expected_tables) != len(actual_tables):
        return False
    if any(nested_cells(before) != nested_cells(after)
           for before, after in zip(expected_tables, actual_tables)):
        return False
    remainder = ANNEX_REMAINDER.search(expected)
    if remainder:

        prefix = expected[:remainder.start()]
        nodes = list(clauses(prefix))
        if (expected[remainder.end():].strip() or not nodes or
                prefix[nodes[-1][0].end():].strip() or not clause_span(actual, nodes[-1][1])):
            return False
        expected = ANNEX_REMAINDER.sub("<현행과 같음>", expected)
    if expected_tables:
        actual_labels = [labels for _, labels, _ in clauses(actual)]
        for match in ANNEX_CLAUSE_RANGE.finditer(expected):
            first, last = match.groups()
            if not any(last == later[-1] and earlier[:-1] == later[:-1]
                       for index, earlier in enumerate(actual_labels) if earlier[-1] == first
                       for later in actual_labels[index + 1:]):
                return False
    return annex_matches(expected, actual)


QUOTED_REPLACEMENT = re.compile(r'“([^”]+)”(?:을|를)\s*“([^”]+)”(?:으)?로\s*한다')


def instruction_patch(entry, previous, instructions):
    if not previous or previous["source"].get("partial") or previous["source"].get("end_unknown"):
        return None
    candidates = [(inst, match) for inst in instructions
                  if compact(entry["제목"]) in compact(inst["text"])
                  and (match := QUOTED_REPLACEMENT.search(inst["text"]))]
    if len(candidates) != 1:
        return None
    inst, match = candidates[0]
    old, new = match.groups()
    before = previous["text"]
    if before.count(old) != 1 or compact(new) not in compact(entry["new_text"]):
        return None
    patched = before.replace(old, new, 1)
    if annex_matches(entry["new_text"], patched):
        return patched, {"clause_evidence": dict(entry["source"], locator={"instruction": inst["ordinal"]}),
                         "patch_method": "operative_instruction"}
    return None


def clause_span(text, target):
    nodes = list(clauses(text))
    indices = [i for i, (_, path, _) in enumerate(nodes) if path == target]
    if len(indices) != 1:
        return None
    i = indices[0]
    match, _, level = nodes[i]
    end = next((later.start() for later, _, depth in nodes[i + 1:] if depth <= level), len(text))
    return match.start(), end
