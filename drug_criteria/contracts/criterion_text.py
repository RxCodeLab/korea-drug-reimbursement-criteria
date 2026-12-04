import re
from bisect import bisect_right
from copy import deepcopy

from drug_criteria.contracts.criteria_constants import KOREAN_MARKERS
from drug_criteria.contracts.table_records import tables_with_paths, view_ranges
from drug_criteria.contracts.text_normalization import normalize_punctuation


_ITEM = rf"(?:[0-9]+|[{KOREAN_MARKERS}])"
_LIST_START = re.compile(rf"^(?:\(?{_ITEM}\)|{_ITEM}\.(?![0-9])|[①-⑳㉮-㉻○◯●□■•※*·ㆍ-])")


def compact_text(text):
    return "".join(normalize_punctuation(text).split())


def _cell_paths(attachment):
    return [(*path, *coordinates) for path, cells in attachment.get("cell_tables", ()) for coordinates in cells]


def _cell_texts(entry):
    texts = {}
    for table, path in tables_with_paths(entry.get("tables", ())):
        root, *nested = path
        prefix = [root["table_index"]]
        for step in nested:
            prefix.extend((step["row"], step["column"], step["table_index"]))
        for cell in table["cells"]:
            key = (*prefix, cell.get("source_row", cell["row"]), cell["col"])
            texts[key] = cell["text"] if key not in texts else ""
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
    if not entry.get("class_no") or len(positions) != len(lines):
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
        view_index = bisect_right(starts, offsets[index + 1] + len(right) - 1) - 1
        if view_index >= 0 and views[view_index]["end"] > offsets[index]:
            continue
        yield index + 1, cell, compact_text(left_text), compact_text(right_text)


def needs_source_paragraphs(entry):
    return any(cell is None for _, cell, _, _ in _wrap_candidates(entry))


def criterion_wraps(entry, attachment):
    if "criterion_wraps" in entry:
        return entry["criterion_wraps"]
    paths = _cell_paths(attachment)
    texts = _cell_texts(entry)
    paragraphs = {None: attachment.get("source_paragraphs", ())}
    lines = entry["body"].split("\n")
    positions = entry.get("line_cells", ())
    wraps = {}
    for index, cell, left, right in _wrap_candidates(entry):
        if cell not in paragraphs:
            text = texts.get(paths[cell], "") if 0 <= cell < len(paths) else ""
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


def criterion_text(entry, attachment, *, wraps=None):
    if wraps is None:
        wraps = criterion_wraps(entry, attachment)
    if not wraps:
        return entry
    body = entry["body"]
    source = entry.get("source_body", body)
    lines = body.split("\n")
    edits = []
    offset = 0
    for index, line in enumerate(lines[:-1], 1):
        offset += len(line) + 1
        if index in wraps:
            following = lines[index]
            edits.append((offset - 1 - len(line) + len(line.rstrip()),
                          offset + len(following) - len(following.lstrip()), wraps[index]))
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
            view.update(start=start + shift, end=previous_end + shift,
                        source_start=source_start + source_shift, source_end=previous_source_end + source_shift)
    return {**entry, "body": _apply_edits(body, edits), "source_body": _apply_edits(source, source_edits),
            "tables": tables}
