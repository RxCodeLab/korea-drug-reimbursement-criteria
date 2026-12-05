import re
from bisect import bisect_right
from copy import deepcopy

from drug_criteria.contracts.criteria_constants import KOREAN_MARKERS
from drug_criteria.contracts.table_records import tables_with_paths, view_ranges
from drug_criteria.contracts.text_normalization import normalize_punctuation


_ITEM = rf"(?:[0-9]+|[{KOREAN_MARKERS}])"
_LIST_START = re.compile(rf"^(?:\(?{_ITEM}\)|{_ITEM}\.(?![0-9])|[①-⑳㉮-㉻○◯●□■•※*·ㆍ-])")
_CHECKBOX = re.compile(r"[□☐☑☒✔✓■]")
_MANUAL_CONTINUATIONS = (
    (re.compile(r"Hemoglo$"), re.compile(r"binuria\b")),
    (re.compile(r"뇌성나트륨이뇨펩타이드$"), re.compile(r"^\(N-terminal")),
    (re.compile(r"Beta-2$"), re.compile(r"^Agonist\b")),
    (re.compile(r"객관적 자료$"), re.compile(r"^\(검사결과지,")),
    (re.compile(r"응급 치료$"), re.compile(r"^\(icatibant ")),
    (re.compile(r"[a-z]$"), re.compile(r"^\+[A-Z]")),
    (re.compile(r"[a-z],$"), re.compile(r"^[A-Z][a-z]+\+")),
    (re.compile(r"연장 치료 가능하며,$"), re.compile(r"^단기치료 시 ")),
)
_MANUAL_WORD_BOUNDARIES = (("Beta-2", "Agonist"),)


def compact_text(text):
    return "".join(normalize_punctuation(text).split())


def _cell_paths(attachment):
    return [(*path, *coordinates) for path, cells in attachment.get("cell_tables", ()) for coordinates in cells]


def _cell_texts(entry, attachment):
    texts = {}
    tables = [*attachment.get("unattached_tables", ()), *entry.get("tables", ())]
    for table, path in tables_with_paths(tables):
        root, *nested = path
        prefix = [root["table_index"]]
        for step in nested:
            prefix.extend((step["row"], step["column"], step["table_index"]))
        for cell in table["cells"]:
            key = (*prefix, cell.get("source_row", cell["row"]), cell["col"])
            texts[key] = cell["text"] if key not in texts and not cell.get("isHeader") else ""
    return texts


def paragraph_evidence(text):
    paragraphs = []
    for paragraph in normalize_punctuation(text).splitlines():
        compact = compact_text(paragraph)
        if not compact:
            continue
        spaces = set()
        length = 0
        for word in paragraph.split()[:-1]:
            length += len(word)
            spaces.add(length)
        paragraphs.append((compact, spaces))
    return paragraphs


def _separators(paragraphs, left, right):
    phrase = left + right
    separators = set()
    previous = ""
    for paragraph, spaces in paragraphs:
        start = paragraph.find(phrase)
        while start >= 0:
            separators.add(" " if start + len(left) in spaces else "")
            start = paragraph.find(phrase, start + 1)
        if previous.endswith(left) and paragraph.startswith(right):
            return None
        previous = paragraph
    return separators


def _wrap_candidates(entry):
    body = entry["body"]
    lines = body.split("\n")
    positions = entry.get("line_cells", ())
    if not (entry.get("class_no") or entry.get("action") == "annex") or len(positions) != len(lines):
        return
    offsets = []
    length = 0
    for line in lines:
        offsets.append(length)
        length += len(line) + 1
    views = [table["view"] for table in view_ranges(entry.get("tables", ()))]
    starts = [view["start"] for view in views]
    for index, (left, right) in enumerate(zip(lines, lines[1:])):
        cell = positions[index]
        if cell != positions[index + 1]:
            continue
        left_text, right_text = left.strip(), right.strip()
        if not left_text or not right_text or left_text.startswith("[표]") or right_text.startswith("[표]"):
            continue
        if _LIST_START.match(normalize_punctuation(right_text)) or compact_text(left_text) in {"-아래-", "-다음-"}:
            continue
        if _CHECKBOX.search(left_text) or _CHECKBOX.search(right_text):
            continue
        view_index = bisect_right(starts, offsets[index + 1] + len(right) - 1) - 1
        if view_index >= 0 and views[view_index]["end"] > offsets[index]:
            continue
        yield index + 1, cell, compact_text(left_text), compact_text(right_text)


def needs_source_paragraphs(entry):
    return any(cell is None or cell < -1 for _, cell, _, _ in _wrap_candidates(entry))


def manual_wrap_candidates(entry, attachment):
    paths = _cell_paths(attachment)
    texts = _cell_texts(entry, attachment)
    lines = entry["body"].split("\n")
    for index, cell, left, right in _wrap_candidates(entry):
        if cell is None or not 0 <= cell < len(paths) or (entry.get("action") == "annex" and len(paths[cell]) > 3):
            continue
        before, after = (normalize_punctuation(line.strip()) for line in lines[index - 1:index + 1])
        if any(end.search(before) and start.match(after) for end, start in _MANUAL_CONTINUATIONS):
            if _separators(paragraph_evidence(texts.get(paths[cell], "")), left, right) is None:
                yield index, left, right


def verified_manual_wraps(candidates, source_paragraphs):
    regular = [evidence for paragraph in source_paragraphs if "\n" not in paragraph
               for evidence in paragraph_evidence(paragraph)]
    manual = [(evidence, breaks) for paragraph in source_paragraphs if "\n" in paragraph
              for evidence in paragraph_evidence(paragraph.replace("\n", ""))
              if (breaks := {len(compact_text(paragraph[:match.start()])) for match in re.finditer("\n", paragraph)})]
    wraps = {}
    for index, left, right in candidates:
        separators = set()
        phrase = left + right
        for (paragraph, spaces), breaks in manual:
            start = paragraph.find(phrase)
            while start >= 0:
                boundary = start + len(left)
                if boundary in breaks:
                    separators.add(" " if boundary in spaces else "")
                start = paragraph.find(phrase, start + 1)
        parallel = _separators(regular, left, right)
        if len(separators) != 1:
            continue
        if parallel and len(parallel) == 1:
            wraps[index] = next(iter(parallel))
        elif any(left.endswith(before) and right.startswith(after) for before, after in _MANUAL_WORD_BOUNDARIES):
            wraps[index] = " "
        else:
            wraps[index] = next(iter(separators))
    return wraps


def criterion_wraps(entry, attachment):
    if "criterion_wraps" in entry:
        return entry["criterion_wraps"]
    paths = _cell_paths(attachment)
    texts = _cell_texts(entry, attachment)
    paragraphs = {None: attachment.get("source_paragraphs", ()),
                  **attachment.get("shape_paragraphs", {})}
    lines = entry["body"].split("\n")
    positions = entry.get("line_cells", ())
    key = entry.get("block_identity"), entry.get("action"), entry.get("row_ordinal", 1)
    wraps = dict(attachment.get("manual_wraps", {}).get(key, {}))
    for index, cell, left, right in _wrap_candidates(entry):
        if cell not in paragraphs:
            path = paths[cell] if 0 <= cell < len(paths) else ()
            text = texts.get(path, "")
            if entry.get("action") == "annex" and len(path) > 3:
                continue
            paragraphs[cell] = paragraph_evidence(text)
        separators = _separators(paragraphs[cell], left, right)
        if (separators == {"", " "} and 1 < index < len(lines) - 1
                and positions[index - 2] == cell == positions[index + 1]):
            before, after = compact_text(lines[index - 2]), compact_text(lines[index + 1])
            if before and after:
                separators = _separators(paragraphs[cell], before + left, right + after)
        if separators and len(separators) == 1:
            wraps[index] = next(iter(separators))
    return wraps


def _apply_edits(text, edits):
    pieces = []
    offset = 0
    for left, right, separator in edits:
        pieces.extend((text[offset:left], separator))
        offset = right
    pieces.append(text[offset:])
    return "".join(pieces)


def _line_edits(text, wraps):
    lines = text.split("\n")
    offset = 0
    for index, (line, following) in enumerate(zip(lines, lines[1:]), 1):
        offset += len(line) + 1
        if index in wraps:
            yield (offset - 1 - len(line) + len(line.rstrip()),
                   offset + len(following) - len(following.lstrip()), wraps[index])


def _table_source_edits(table, source):
    if table.get("shape") != "record":
        return []
    source_lines = source.split("\n")
    lines = [compact_text(line) for line in source_lines]
    if lines[0] == "[표]":
        lines[0] = ""
    paragraphs = _table_paragraphs(table, "".join(lines))
    ends = []
    for text, _, _ in paragraphs:
        ends.append((ends[-1] if ends else 0) + len(text))
    if not ends:
        return []
    wraps = {}
    offset = 0
    for index, (left, right) in enumerate(zip(lines, lines[1:]), 1):
        offset += len(left)
        if not left or not right or _LIST_START.match(normalize_punctuation(source_lines[index].lstrip())):
            continue
        paragraph = bisect_right(ends, offset - len(left))
        if offset + len(right) <= ends[paragraph] and paragraphs[paragraph][2]:
            start = ends[paragraph - 1] if paragraph else 0
            wraps[index] = " " if offset - start in paragraphs[paragraph][1] else ""
    return list(_line_edits(source, wraps))


def _table_paragraphs(table, source):
    rows = {}
    for cell in sorted(table["cells"], key=lambda cell: (cell["row"], cell["col"])):
        rows.setdefault(cell["row"], []).extend(
            (text, spaces, not cell["isHeader"]) for text, spaces in paragraph_evidence(cell["text"])
        )
    row_texts = [("".join(text for text, _, _ in paragraphs), paragraphs) for paragraphs in rows.values() if paragraphs]
    if source == "".join(text for text, _ in row_texts):
        return [paragraph for _, paragraphs in row_texts for paragraph in paragraphs]
    texts = sorted(text for text, _ in row_texts)
    if any(right.startswith(left) for left, right in zip(texts, texts[1:])):
        return []
    result = []
    offset = 0
    for text, paragraphs in row_texts:
        if not source.startswith(text, offset):
            return []
        while source.startswith(text, offset):
            result.extend(paragraphs)
            offset += len(text)
    return result if offset == len(source) else []


def criterion_text(entry, attachment, *, wraps=None):
    if wraps is None:
        wraps = criterion_wraps(entry, attachment)
    if not wraps and not (entry.get("class_no") and "source_body" in entry):
        return entry
    body = entry["body"]
    source = entry.get("source_body", body)
    edits = list(_line_edits(body, wraps))
    tables = deepcopy(entry.get("tables", ()))
    source_edits = []
    shift = source_shift = previous_end = previous_source_end = edit_index = 0
    for table in [*view_ranges(tables), None]:
        view = table["view"] if table is not None else None
        start = view["start"] if view else len(body)
        source_start = view["source_start"] if view else len(source)
        same_prose = body[previous_end:start] == source[previous_source_end:source_start]
        while edit_index < len(edits) and edits[edit_index][1] <= start:
            left, right, separator = edits[edit_index]
            difference = len(separator) - (right - left)
            shift += difference
            if same_prose:
                delta = previous_source_end - previous_end
                source_edits.append((left + delta, right + delta, separator))
                source_shift += difference
            edit_index += 1
        if view:
            previous_end = view["end"]
            previous_source_end = view["source_end"]
            relocated_source_start = source_start + source_shift
            if entry.get("class_no") and "source_body" in entry:
                for left, right, separator in _table_source_edits(table, source[source_start:previous_source_end]):
                    source_edits.append((source_start + left, source_start + right, separator))
                    source_shift += len(separator) - (right - left)
            view.update(start=start + shift, end=previous_end + shift,
                        source_start=relocated_source_start, source_end=previous_source_end + source_shift)
    if not edits and not source_edits:
        return entry
    return {**entry, "body": _apply_edits(body, edits), "source_body": _apply_edits(source, source_edits),
            "tables": tables}
