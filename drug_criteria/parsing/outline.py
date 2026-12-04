import re
from collections import Counter, defaultdict
from dataclasses import dataclass, field

from drug_criteria.contracts.criteria_constants import KOREAN_MARKERS
from drug_criteria.contracts.table_text import llm_view
from drug_criteria.contracts.table_records import view_ranges


SPECIAL_MARKERS = "□○-ㆍ·※"
FORM_FIELD_RANK = 8
_REFERENCE_PAGES = re.compile(r"\b(?:19|20)\d{2};\s*\d+(?:\(\d+\))?:\s*\d+\s*[-–]\s*\d*$")
_INEQUALITY_CONTINUATION = re.compile(r"\d+\)이\s")
_PAGE_NUMBER = re.compile(r"-\s*\d+\s*-")
_RANGE_SEPARATOR = re.compile(r"\s*(?:[.．]?\s*[~〜～∼–-]|,)\s*")


def _is_separator(line):
    return "".join(line.split()) in ("-다음-", "-아래-")


def _marker(line):
    if not line:
        return None
    first = line[0]
    if first in SPECIAL_MARKERS:
        if first == "-" and _is_separator(line):
            return None
        return first, None, None
    if "①" <= first <= "⑳":
        return first, 6, ord(first) - ord("①") + 1
    if "㉮" <= first <= "㉻":
        return first, 7, ord(first) - ord("㉮") + 1

    opening = first in "(（"
    token = line[1:] if opening else line
    end = 0
    if token and token[0] in KOREAN_MARKERS:
        end = 1
        index = KOREAN_MARKERS.index(token[0]) + 1
        korean = True
    else:
        while end < len(token) and "0" <= token[end] <= "9":
            end += 1
        if not end:
            return None
        index = int(token[:end])
        korean = False
    punctuation = token[end:end + 1]
    if punctuation in (")", "）"):
        rank = (4 if opening else 2) + korean
    elif punctuation in (".", "．") and not opening:
        if not korean and token[end + 1:end + 2].isdigit():
            return None
        rank = int(korean)
    else:
        return None
    return line[:end + 1 + opening], rank, index


def heading_path(body):
    stack = []
    note = ""
    bracket = ""
    for line in body.split("\n"):
        label = line.strip()
        marker = _marker(label)
        if marker and marker[1] is not None:
            _, rank, _ = marker
            while stack and stack[-1][0] >= rank:
                stack.pop()
            stack.append((rank, label))
            note = bracket = ""
        elif label.startswith("※") and len(label) < 45:
            note, bracket = label, ""
        elif label.startswith("[") and label.endswith("]") and label != "[표]" and len(label) < 60:
            bracket = label
    return " > ".join([label for _, label in stack] + [label for label in (note, bracket) if label])


def table_block(lines, table=None, title=""):
    text = llm_view(table, title, table["view"]["heading"]) if table else "\n".join(lines)
    return {"kind": "table", "text": text}


def _node_id(parent_id, segment):
    return f"{parent_id}/{segment}" if parent_id else segment


def _range_end(line, marker, rank, number):
    separator = _RANGE_SEPARATOR.match(line, len(marker))
    if separator is None:
        return None
    end = marker, rank, number
    offset = len(marker)
    while separator is not None:
        following = _marker(line[separator.end():])
        if (following is None or following[1] != rank or following[2] <= end[2]
                or (separator[0].strip() == "," and following[2] != end[2] + 1)):
            return None
        end = following
        offset = separator.end() + len(end[0])
        separator = _RANGE_SEPARATOR.match(line, offset)
    label = "".join(line[offset:].split()).strip(".．。")
    if label.startswith(("(", "（")) and label.endswith((")", "）")):
        label = label[1:-1].rstrip(".．。")
    if label in {"현행과같음", "현행", "생략"}:
        return end[2], end[0], label == "생략"
    return None


def _form_fields(markers, indents, table_boundaries):
    fields = {}
    group = None
    heading = heading_indent = previous_field = 0
    for index, (marker, following) in enumerate(zip(markers, markers[1:] + [None])):
        if index in table_boundaries:
            group = None
        if marker is None or marker[1] is None:
            continue
        if marker[1] != 6:
            group = None
            continue
        number = marker[2]
        next_field = (following and following[1] == 6 and indents[index + 1] > indents[index]
                      and index + 1 not in table_boundaries)
        if number == 1 and next_field and following[2] == 1:
            group, heading, heading_indent, previous_field = index, number, indents[index], 0
        elif group is not None:
            if (number == heading + 1 and indents[index] == heading_indent and next_field
                    and following[2] >= number and (number <= previous_field or following[2] == number)):
                heading = number
            elif indents[index] > heading_indent:
                fields[index] = group
                previous_field = number
            else:
                group = None
    return fields


def _numbering_context(lines, markers, indents, boundaries, scopes):
    groups = defaultdict(list)
    for index, scope in enumerate(scopes):
        groups[scope].append(index)
    fields = {}
    nested_starts = set()
    for indices in groups.values():
        local_markers = [markers[index] for index in indices]
        local_indents = [indents[index] for index in indices]
        local_boundaries = {local for local, index in enumerate(indices) if index in boundaries}
        for index, group in _form_fields(local_markers, local_indents, local_boundaries).items():
            fields[indices[index]] = indices[group]
        following = None
        for local in range(len(indices) - 1, -1, -1):
            index = indices[local]
            marker = local_markers[local]
            if local and marker and marker[1:] == (2, 1) and _is_separator(lines[indices[local - 1]]):
                end = _range_end(lines[index], *marker)
                if (end is not None or (following is not None and local_markers[following][1:] == (2, 2)
                                        and local_indents[following] == local_indents[local])):
                    nested_starts.add(index)
            if local_markers[local] is not None:
                following = local
            if local in local_boundaries:
                following = None
    return fields, nested_starts


@dataclass
class _OutlineScope:
    stack: list = field(default_factory=list)
    last_numbers: dict = field(default_factory=dict)
    special: dict | None = None
    after_table: int = 0
    previous_text: str = ""
    previous_line: int = -1


def _editorial_gap(lines, markers, indents, scopes, previous, editorial, current):
    cell = scopes[current]
    if not isinstance(cell, int) or cell < 0:
        return None
    label = "".join(lines[editorial].split())
    if (label not in {"(중략)", "(현행과같음)"}
            or not indents[previous] == indents[editorial] == indents[current]
            or any(lines[editorial + 1:current])):
        return None
    if not any(lines[previous + 1:editorial]):
        return label
    resumed = False
    for index in range(editorial - 1, previous, -1):
        if _PAGE_NUMBER.fullmatch(lines[index]):
            return label if resumed else None
        if scopes[index] == cell and lines[index]:
            if markers[index] and markers[index][1] is not None:
                return None
            resumed = True
    return None


def parse(body, tables=None, *, front_matter=None, entry_id=None, attachment_role=None, line_cells=None):
    metadata = {} if front_matter is None else dict(front_matter)
    identity = metadata.get("block_identity", "") if entry_id is None else entry_id
    tree = {"id": identity, "front_matter": metadata, "children": [], "warnings": []}
    lines = body.split("\n") if body else []
    stripped = [line.strip() for line in lines]
    markers = [_marker(line) for line in stripped]
    indents = [len(line) - len(line.lstrip()) for line in lines]
    offset = 0
    line_numbers = {}
    for index, line in enumerate(lines):
        line_numbers[offset] = index
        line_numbers[offset + len(line)] = index + 1
        offset += len(line) + 1
    structured = {line_numbers[view["start"]]: (line_numbers[view["end"]], table)
                  for table in view_ranges(tables or ())
                  if (view := table["view"])["start"] in line_numbers and view["end"] in line_numbers}
    table_boundaries = {*structured, *(end for end, _ in structured.values()),
                        *(index for index, line in enumerate(stripped) if line == "[표]")}
    scopes = [None] * len(lines)
    if line_cells is not None:
        for index, cell in enumerate(line_cells):
            if cell is None:
                if index == 0 or line_cells[index - 1] is not None or index in table_boundaries:
                    scopes[index] = ("block", index)
                else:
                    scopes[index] = scopes[index - 1]
            else:
                scopes[index] = ("unknown", index) if cell == -1 else cell
        for start, (end, _) in structured.items():
            if 0 < start < end < len(scopes):
                outer = line_cells[start - 1]
                if outer is not None and outer >= 0 and outer == line_cells[end]:
                    scopes[start:end] = [outer] * (end - start)
                    table_boundaries.difference_update((start, end))
    form_fields, nested_starts = ({}, set())
    if line_cells is not None or attachment_role == "annex":
        form_fields, nested_starts = _numbering_context(stripped, markers, indents, table_boundaries, scopes)
    states = defaultdict(_OutlineScope)
    sibling_counts = {}
    position = 0

    while position < len(lines):
        start = position
        position += 1
        line = stripped[start]
        marker, rank, number = markers[start] or ("", None, None)
        indent = indents[start]
        state = states[scopes[start]]
        stack = state.stack
        previous_text, previous_content = state.previous_text, state.previous_line
        if line:
            state.previous_text, state.previous_line = line, start
        if line_cells is not None and (
            (rank == 0 and line == marker and _REFERENCE_PAGES.search(previous_text))
            or (rank == 2 and isinstance(scopes[start], int) and scopes[start] >= 0
                and previous_content == start - 1 and previous_text.endswith("≥")
                and _INEQUALITY_CONTINUATION.match(line))
        ):
            marker, rank, number = "", None, None
        if start in form_fields:
            rank = FORM_FIELD_RANK
        if rank is not None:
            matching = [depth for depth, (active_rank, _, _) in enumerate(stack) if active_rank == rank]
            if matching and not (
                start in nested_starts and stack[-1][0] > 2 and indent > stack[-1][1]
                and stack[-1][2]["source_lines"][0] > state.after_table
            ):
                depth = next((depth for depth in reversed(matching) if stack[depth][1] <= indent), matching[0])
                del stack[depth:]
            state.special = None

        parent = stack[-1][2] if stack else tree
        if marker:
            kind = "item" if rank is not None else "special"
            node = {"kind": kind, "text": lines[start]}
            segment = marker
        elif start in structured or line == "[표]":
            if state.special is not None:
                parent = state.special
            if start in structured:
                position, table = structured[start]
                node = table_block(lines[start:position], table, metadata.get("title", ""))
            else:
                while position < len(lines) and stripped[position] and markers[position] is None and position not in structured:
                    position += 1
                node = table_block(lines[start:position])
            state.after_table = position
            segment = f"@table-{start + 1}"
        else:
            if not line or _is_separator(line):
                state.special = None
            if state.special is not None:
                parent = state.special
            node = {"kind": "text", "text": lines[start]}
            segment = f"@text-{start + 1}"

        parent_id = parent["id"]
        if marker:
            key = parent_id, segment
            count = sibling_counts.get(key, 0) + 1
            sibling_counts[key] = count
            if count > 1:
                segment = f"{segment}~{count}"
        node.update(
            id=_node_id(parent_id, segment),
            marker=marker,
            level=parent.get("level", 0) + 1,
            children=[],
            source_lines=[start + 1, position],
        )
        parent["children"].append(node)

        if rank is not None:
            key = form_fields.get(start, parent_id), rank
            previous = state.last_numbers.get(key)
            deleted = "".join(line[len(marker):].split()) == "<삭제>"
            if previous is not None:
                previous_number, previous_marker, previous_line, previous_range = previous
                if number > previous_number + 1 and not deleted:
                    if previous_line <= state.after_table:
                        previous_range = None
                    elif editorial := _editorial_gap(stripped, markers, indents, scopes, previous_line - 1,
                                                     previous_content, start):
                        previous_range = number - 1, previous_marker, editorial == "(중략)"
                    end_number, end_marker, omitted = previous_range or (previous_number, previous_marker, False)
                    diagnostic = {
                        "type": "marker_skip", "previous_marker": end_marker, "previous_line": previous_line,
                        "marker": marker, "line": start + 1, "id": node["id"],
                    }
                    if number > end_number + 1:
                        tree["warnings"].append(diagnostic)
                    elif omitted and number == end_number + 1:
                        diagnostic.update(type="marker_omission", previous_marker=previous_marker)
                        tree.setdefault("infos", []).append(diagnostic)
            if previous is None or not deleted or number <= previous[0] + 1:
                state.last_numbers[key] = number, marker, start + 1, _range_end(line, marker, rank, number)
            stack.append((rank, indent, node))
        elif marker:
            state.special = node

    return tree


def walk_nodes(tree):
    for child in tree["children"]:
        yield child
        yield from walk_nodes(child)


def render_text(tree):
    return "\n".join(node["text"] for node in sorted(walk_nodes(tree), key=lambda node: node["source_lines"][0]))


def _markdown_line(line):
    line = line.strip()
    marker = _marker(line)
    if marker and marker[1] in (0, 2):
        position = len(marker[0]) - 1
        line = line[:position] + "\\" + line[position:]
    elif line.startswith(("-", "+", "*", "#", ">")):
        line = "\\" + line
    return line


def render_markdown(tree):
    metadata = tree["front_matter"]
    title = metadata.get("title", "본문")
    if metadata.get("class"):
        title = f"[{metadata['class']}] {title}"
    lines = [f"## {title}", ""]
    for node in walk_nodes(tree):
        prefix = "  " * (node["level"] - 1) + "- "
        body = node.get("llm_lines", node["text"].split("\n"))
        lines.extend(prefix + _markdown_line(line) if line.strip() else "" for line in body)
    return "\n".join(lines).rstrip() + "\n"


def entry_trees(document):
    entries = document["entries"]
    roles = {attachment["ordinal"]: attachment["role"] for attachment in document.get("attachments", ())}
    identity_counts = Counter(entry["block_identity"] for entry in entries)
    attachment_counts = Counter((entry["block_identity"], entry["attachment_ordinal"]) for entry in entries)
    version = document["version"]
    for entry in entries:
        identity = entry["block_identity"]
        ordinal = entry["attachment_ordinal"]
        entry_id = f"{identity}::attachment-{ordinal}" if identity_counts[identity] > 1 else identity
        if attachment_counts[identity, ordinal] > 1:
            entry_id += f"::action-{entry['action']}::row-{entry.get('row_ordinal', 1)}"
        metadata = {
            "block_identity": identity,
            "class": entry["class_no"],
            "title": entry["title"],
            "notice_number": version["발령번호"],
            "effective_date": version["시행일자"],
            "attachment_ordinal": ordinal,
            "attachment_sha256": entry["attachment_sha256"],
        }
        yield entry, parse(entry["body"], entry.get("tables"), front_matter=metadata,
                           entry_id=entry_id, attachment_role=roles.get(ordinal), line_cells=entry.get("line_cells"))
