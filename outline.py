import re
from collections import Counter

from tables import llm_view, view_ranges


KOREAN_MARKERS = "가나다라마바사아자차카타파하"
SPECIAL_MARKERS = "□○-ㆍ·※"
FORM_FIELD_RANK = 8
_UNCHANGED_RANGE_LABEL = re.compile(r"^[(（]?\s*(?:현\s*행|생\s*략)")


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
    suffix = line[len(marker):].lstrip()
    if suffix.startswith(("~", "～", "∼", "-", "–")):
        rest = suffix[1:].lstrip()
        end = _marker(rest)
        if (end and end[1] == rank and end[2] >= number
                and _UNCHANGED_RANGE_LABEL.match(rest[len(end[0]):].lstrip())):
            return end[2], end[0]
    return number, marker


def _form_fields(markers, indents):
    fields = {}
    group = None
    heading = heading_indent = previous_field = 0
    for index, (marker, following) in enumerate(zip(markers, markers[1:] + [None])):
        if marker is None or marker[1] is None:
            continue
        if marker[1] != 6:
            group = None
            continue
        number = marker[2]
        next_field = (following and following[1] == 6 and indents[index + 1] > indents[index])
        if number == 1 and next_field and following[2] == 1:
            group, heading, heading_indent, previous_field = index, number, indents[index], 0
        elif group is not None:
            if (number == heading + 1 and indents[index] == heading_indent and next_field
                    and following[2] >= number and (number <= previous_field or following[2] == number)):
                heading = number
            elif number > previous_field or indents[index] > heading_indent:
                fields[index] = group
                previous_field = number
            else:
                group = None
    return fields


def _starts_nested_numbering(lines, markers, indents, index, stack):
    if (index == 0 or not _is_separator(lines[index - 1])
            or not stack or stack[-1][0] <= 2 or indents[index] <= stack[-1][1]):
        return False
    for following in range(index + 1, len(markers)):
        marker = markers[following]
        if marker is not None:
            return marker[1:] == (2, 2) and indents[following] == indents[index]
    return False


def parse(body, tables=None, *, front_matter=None, entry_id=None):
    metadata = {} if front_matter is None else dict(front_matter)
    identity = metadata.get("block_identity", "") if entry_id is None else entry_id
    tree = {"id": identity, "front_matter": metadata, "children": [], "warnings": []}
    lines = body.split("\n") if body else []
    stripped = [line.strip() for line in lines]
    markers = [_marker(line) for line in stripped]
    indents = [len(line) - len(line.lstrip()) for line in lines]
    form_fields = _form_fields(markers, indents)
    offset = 0
    line_numbers = {}
    for index, line in enumerate(lines):
        line_numbers[offset] = index
        line_numbers[offset + len(line)] = index + 1
        offset += len(line) + 1
    structured = {line_numbers[view["start"]]: (line_numbers[view["end"]], table)
                  for table in view_ranges(tables or ())
                  if (view := table["view"])["start"] in line_numbers and view["end"] in line_numbers}
    stack = []
    sibling_counts = {}
    last_numbers = {}
    special = None
    position = 0

    while position < len(lines):
        start = position
        position += 1
        line = stripped[start]
        marker, rank, number = markers[start] or ("", None, None)
        indent = indents[start]
        if start in form_fields:
            rank = FORM_FIELD_RANK
        if rank is not None:
            matching = [depth for depth, (active_rank, _, _) in enumerate(stack) if active_rank == rank]
            if matching and not (
                rank == 2 and number == 1
                and _starts_nested_numbering(stripped, markers, indents, start, stack)
            ):
                depth = next((depth for depth in reversed(matching) if stack[depth][1] <= indent), matching[0])
                del stack[depth:]
            special = None

        parent = stack[-1][2] if stack else tree
        if marker:
            kind = "item" if rank is not None else "special"
            node = {"kind": kind, "text": lines[start]}
            segment = marker
        elif start in structured or line == "[표]":
            if special is not None:
                parent = special
            if start in structured:
                position, table = structured[start]
                node = table_block(lines[start:position], table, metadata.get("title", ""))
            else:
                while position < len(lines) and stripped[position] and markers[position] is None and position not in structured:
                    position += 1
                node = table_block(lines[start:position])
            segment = f"@table-{start + 1}"
        else:
            if not line or _is_separator(line):
                special = None
            if special is not None:
                parent = special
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
            previous = last_numbers.get(key)
            if previous is not None and number > previous[0] + 1:
                tree["warnings"].append({
                    "type": "marker_skip",
                    "previous_marker": previous[1],
                    "previous_line": previous[2],
                    "marker": marker,
                    "line": start + 1,
                    "id": node["id"],
                })
            end_number, end_marker = _range_end(line, marker, rank, number)
            last_numbers[key] = end_number, end_marker, start + 1
            stack.append((rank, indent, node))
        elif marker:
            special = node

    return tree


def walk_nodes(tree):
    for child in tree["children"]:
        yield child
        yield from walk_nodes(child)


def render_text(tree):
    return "\n".join(node["text"] for node in walk_nodes(tree))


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
        tree = parse(entry["body"], entry.get("tables"), front_matter=metadata, entry_id=entry_id)
        if roles.get(ordinal) in {"notice", "comparison"} and tree["warnings"]:
            tree["infos"], tree["warnings"] = tree["warnings"], []
        yield entry, tree
