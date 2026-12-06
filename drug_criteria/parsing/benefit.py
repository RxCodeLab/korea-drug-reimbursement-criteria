import re
from collections import Counter
from datetime import date

from drug_criteria.contracts.text_normalization import normalize_punctuation
from drug_criteria.parsing.documents import (
    ExtractionError,
    _extract_text_payload,
    _rhwp_json,
    extract_document,
)
from drug_criteria.parsing.table_placement import _nested_cell_lines


PARSER_VERSION = "benefit-tables-8"


SHADOW_PARSER_VERSION = "benefit-tables-9-shadow"


FIELDS = {"항목": "item", "제목": "title", "세부인정사항": "body",
          "세부인정기준": "body", "인정기준": "body", "세부기준": "body"}


OLD_HEADER = re.compile(r"현행(?:안|기준|\(안\))?")


NEW_HEADER = re.compile(r"(?:개정|변경|개선)(?:안|기준|\(안\))?")


TOP = re.compile(r"^(?:[Ⅰ-Ⅻ]+|[IVX]+)\s*[.．]\s*\S")


CHAPTER = re.compile(r"^제\s*\d+(?:[·ㆍ]\d+)?\s*(장|절|관)\s*\S")


ANNEX = re.compile(r"^[\[<]?(?:별표|별지|별첨)\s*(?:제?\s*\d|[\]>])")


NUMBERED = re.compile(r"^\d+\s*[.．]\s*\S")


MARK = re.compile(r"^[<〈《\[(]?(신설|삭제)[>〉》\])]?$")


SAME = r"(?:현\s*행\s*과\s*(?:같\s*음|동\s*일)|현\s*행\s*유\s*지|변\s*[경동]\s*없\s*음)"


OMISSION = re.compile(rf"[<〈《【〔『\[(]\s*(?:생\s*략|{SAME})\s*[>〉》】〕』\])]"
                      rf"|(?m:^[^\S\n]*(?:생\s*략|{SAME})[^\S\n]*$)")


SAME_LABEL = re.compile(rf"[<〈《\[(]?\s*{SAME}\s*[>〉》\])]?")


INSTRUCTION = re.compile(r"(?:으로\s*한다|[과와]\s*같이\s*한다|로\s*한다|(?:신설|삭제|변경|개정|정정|대체|수정)\s*한다)\s*\.")


AMENDMENT = re.compile(r"(?:일부를\s*)?다음\s*과\s*같이\s*(?:개정|정정|변경)\s*한다\s*\.")


COMPARISON = re.compile(r"신\s*[·․ㆍ]?\s*구\s*조\s*문\s*대\s*비\s*표")


ADDENDUM = re.compile(r"(?m)^\s*부\s*칙\s*$")


EXPLICIT_START = re.compile(r"(?<!\d)(\d{4})\s*년\s*(\d{1,2})\s*월\s*(\d{1,2})\s*일\s*부터\s*시행")


SUPPORTED = {"hwp", "hwpx", "pdf"}


RANK = {"hwpx": 0, "hwp": 1, "pdf": 2}


def compact(value):
    return re.sub(r"\s+", "", normalize_punctuation(value))


def cell_text(cell):
    return normalize_punctuation("\n".join(_nested_cell_lines(cell["text"], cell.get("nested", []))))


def locator(table, cells, start, end):
    return {"table": table["index"], "rows": [start, end], "cells": sorted(
        { (cell["row"], cell["col"]) for cell in cells }
    )}


def comparison_columns(cells):
    current = next((c for c in cells if OLD_HEADER.fullmatch(compact(c["text"]))), None)
    revised = next((c for c in cells if NEW_HEADER.fullmatch(compact(c["text"]))), None)
    if current and revised and current["col"] < revised["col"]:
        return ((current["col"], revised["col"]),
                (revised["col"], revised["col"] + revised["colSpan"]))
    return None


def heading_path(path, value):
    headings = path.copy()
    saw_top = False
    for line in value.splitlines():
        line = line.strip()
        if not line:
            continue
        match = CHAPTER.match(line)
        if TOP.match(line):
            level = 0
            saw_top = True
        elif match:
            level = {"장": 1, "절": 2, "관": 3}[match[1]]
        elif ANNEX.match(line):
            level = 4
        elif headings and (NUMBERED.match(line) or compact(line) == "일반사항"):
            level = 1
        elif saw_top and headings[-1][0] == 0:
            headings[-1] = (0, f"{headings[-1][1]} {line}")
            continue
        else:
            return None
        headings = [(depth, heading) for depth, heading in headings if depth < level]
        headings.append((level, line))
    return headings if headings else None


def field_map(cells, bounds):
    lo, hi = bounds
    fields = {FIELDS[v]: c["col"] for c in cells if lo <= c["col"] < hi
              and (v := compact(c["text"])) in FIELDS}
    return fields if {"title", "body"} <= fields.keys() else None


def material_fields(path, cells, bounds):
    lo, hi = bounds
    if (path and compact(path[0][1]).startswith(("Ⅲ.치료재료", "III.치료재료"))
            and len(cells) == 2 and cells[0]["col"] == lo
            and cells[0]["col"] + cells[0]["colSpan"] == cells[1]["col"]
            and cells[1]["col"] + cells[1]["colSpan"] == hi):
        return {"title": lo, "body": cells[1]["col"]}
    return None


def clause_prefix(value):
    match = re.match(r"^\s*(?:(\d+)([.)])|([가-하])([.)]))\s+", value)
    if not match:
        return None
    number, numeric_style, letter, letter_style = match.groups()
    return ("number" if number else "letter", numeric_style or letter_style,
            int(number) if number else "가나다라마바사아자차카타파하".find(letter))


def shadow_continuation(active, row, values, covered, by_row, bounds, fields):
    if not active or not fields or active["end"] != row or active["bounds"] != bounds:
        return False
    lo, hi = bounds
    body_column = active["body_column"]
    if fields["body"] != body_column or any(
            c["col"] < body_column or c["col"] + c["colSpan"] > hi
            or ANNEX.match(c["text"].strip()) or MARK.fullmatch(compact(c["text"]))
            or heading_path([], c["text"]) or c.get("nested") for c in values):
        return False
    layout = tuple((c["col"], c["colSpan"]) for c in covered if body_column <= c["col"] < hi)
    if layout != active["body_layout"] or len(values) != 1:
        return False
    following = [c for c in by_row.get(row + 1, ()) if body_column <= c["col"] < hi]
    if following and tuple(sorted((c["col"], c["colSpan"]) for c in following)) != layout:
        return False
    owner = active["item_cell"]
    if owner and owner["text"].strip() and any(c is owner for c in covered):
        return True
    if not active["body"]:
        return False
    previous = clause_prefix(active["body"][-1].splitlines()[-1])
    current = clause_prefix(values[0]["text"])
    return bool(previous and current and previous[:2] == current[:2]
                and previous[2] >= 0 and current[2] == previous[2] + 1)


def shifted_fields(row, covered, by_row, bounds, fields, path):
    if not fields or not path or "item" not in fields or len(covered) != 3:
        return None
    lo, hi = bounds
    item, title, body = covered
    if not (item["col"] in (lo, lo + 1) and title["col"] == fields["title"] + 1
            and body["col"] == fields["body"] and body["col"] + body["colSpan"] == hi
            and item["col"] + item["colSpan"] == title["col"]
            and title["col"] + title["colSpan"] == body["col"]
            and item["row"] == title["row"] == row and item["rowSpan"] == title["rowSpan"]
            and title["rowSpan"] > 1 and item["text"].strip() and title["text"].strip()
            and body["text"].strip() and not any(c.get("nested") for c in (item, title))
            and not any(pattern.search(title["text"]) for pattern in (OMISSION, ANNEX))
            and not MARK.fullmatch(compact(title["text"]))):
        return None
    opposite = [c for c in sorted(by_row[row], key=lambda c: c["col"]) if c["col"] < lo]
    if len(opposite) < 3:
        return None
    peer_item, peer_title, peer_body = opposite[-3:]
    if not (peer_item["row"] == peer_title["row"] == row
            and compact(peer_item["text"]) == compact(item["text"])
            and compact(peer_title["text"]) == compact(title["text"])
            and peer_item["rowSpan"] == peer_title["rowSpan"] == title["rowSpan"]
            and peer_body["col"] + peer_body["colSpan"] == item["col"]):
        return None
    last = row + title["rowSpan"] - 1
    for adjacent in (row + 1, last):
        if not any(c["col"] == body["col"] and c["colSpan"] == body["colSpan"]
                   for c in by_row.get(adjacent, ())):
            return None
    return {"item": item["col"], "title": title["col"], "body": body["col"]}


def side_rows(table, bounds, whole_rows, sections=(), *, extend_body=False, shadow=False):
    lo, hi = bounds
    by_row = {}
    for cell in table["cells"]:
        for row in range(cell["row"], cell["row"] + cell["rowSpan"]):
            by_row.setdefault(row, []).append(cell)
    path, fields = [], None
    records, unresolved, payload_rows = [], [], set()
    active = None
    section_bounds = dict(sections)
    for row in range(table["rows"]):
        if row in section_bounds:
            lo, hi = section_bounds[row]
            if shadow:
                active = None
        covered = sorted((c for c in by_row.get(row, []) if lo <= c["col"] < hi),
                         key=lambda c: c["col"])
        anchors = [c for c in covered if c["row"] == row]
        values = [c for c in anchors if c["text"].strip() or c.get("nested")]
        if row in whole_rows and (heading := heading_path(path, whole_rows[row])):
            path = heading
            active = None
            continue
        if any(c["col"] == lo and c["colSpan"] >= hi - lo
               and (OLD_HEADER.fullmatch(compact(c["text"])) or NEW_HEADER.fullmatch(compact(c["text"])))
               for c in values):
            active = None
            continue
        new_fields = field_map(anchors, (lo, hi))
        if new_fields:
            fields = new_fields
            active = None
            continue
        if not values:
            if shadow and active and row >= active["end"]:
                active = None
            continue
        if len(values) == 1 and values[0]["col"] == lo and values[0]["colSpan"] >= hi - lo:
            heading = heading_path(path, values[0]["text"])
            if heading is not None and not MARK.fullmatch(compact(values[0]["text"])):
                path = heading
                active = None
                continue
        payload_rows.add(row)
        material = material_fields(path, covered, (lo, hi))

        item_column = lo if fields and "item" in fields and not material else None
        item = next((c for c in covered if c["col"] == item_column), None)
        if item and len(covered) >= 3 and covered[0] is item:
            row_fields = {"item": lo, "title": covered[1]["col"], "body": covered[2]["col"]}
        elif fields and "item" not in fields and len(covered) >= 2:
            row_fields = {"title": covered[0]["col"], "body": covered[1]["col"]}
        else:
            row_fields = fields
        row_fields = material or row_fields
        identity_markers = [c for c in values if not row_fields or c["col"] != row_fields.get("item")
                            or (c["colSpan"] > 1 and MARK.fullmatch(compact(c["text"])))]
        markers = [MARK.fullmatch(compact(c["text"])) for c in identity_markers]
        if ((active is None or row >= active["end"]) and markers
                and (row_fields is None or any(c["col"] <= row_fields["title"] for c in identity_markers)
                     or not any(c["col"] == row_fields["title"] for c in values))
                and all(markers) and len({match[1] for match in markers}) == 1):
            records.append({"marker": markers[0][1], "row": row,
                            "end": max(c["row"] + c["rowSpan"] for c in values), "cells": values})
            active = None
            continue
        if row_fields is None:

            row_fields = ({"item": lo, "title": lo + 1, "body": lo + 2} if hi - lo == 3
                      else {"title": lo, "body": lo + 1} if hi - lo == 2 else None)
        if shadow:
            if active and active.get("shifted_title") in covered and row < active["end"]:
                row_fields = active["row_fields"]
            else:
                shifted = shifted_fields(row, covered, by_row, (lo, hi), fields, path)
                if shifted:
                    row_fields = shifted
        title = next((c for c in covered if row_fields and c["col"] == row_fields["title"]), None)
        continuation = (
            extend_body and not shadow and row_fields and fields and active and active["end"] >= row
            and all(c["col"] >= row_fields["body"] and c["col"] + c["colSpan"] <= hi for c in values)
            and (title is None or not title["text"].strip())
        )
        if shadow and (not title or not title["text"].strip()):
            continuation = shadow_continuation(active, row, values, covered, by_row, (lo, hi), fields)
            if continuation:
                row_fields = active["row_fields"]
        if continuation:
            active["end"] = max(active["end"], row + 1)
        elif not title or not title["text"].strip() or MARK.fullmatch(compact(title["text"])):
            unresolved.append((row, values, "제목 열 또는 셀을 판별할 수 없음"))
            active = None
            continue
        elif title["row"] == row:
            item = next((c for c in covered if c["col"] == row_fields.get("item")), None)
            active = {"row": row, "end": row + title["rowSpan"], "title": title["text"].strip(),
                      "item": item["text"].strip() if item else "", "path": [text for _, text in path],
                      "cells": [c for c in [item, title] if c], "body": []}
            if shadow:
                active.update(bounds=(lo, hi), item_cell=item, row_fields=row_fields,
                              body_column=row_fields["body"], shifted_title=title,
                              body_layout=tuple((c["col"], c["colSpan"]) for c in covered
                                                if row_fields["body"] <= c["col"] < hi))
            records.append(active)
        if not active or row >= active["end"]:
            unresolved.append((row, values, "병합된 기준 본문을 제목에 연결할 수 없음"))
            continue
        body = [c for c in covered if row_fields["body"] <= c["col"] < hi]
        known = {(c["row"], c["col"]) for c in active["cells"]}
        body = [c for c in body if (c["row"], c["col"]) not in known]
        active["cells"].extend(body)
        pieces = [cell_text(c).strip() for c in body]
        if any(pieces):
            active["body"].append(" | ".join(pieces).rstrip(" |"))
    return records, unresolved, payload_rows


def parse_comparison(table, *, shadow=False):
    if shadow:
        return comparison_with_layout(table, extend_body=True, shadow=True)
    baseline = comparison_with_layout(table, extend_body=False)
    if baseline is None or not any(issue["reason"] == "제목 열 또는 셀을 판별할 수 없음" for issue in baseline[1]):
        return baseline
    extended = comparison_with_layout(table, extend_body=True)

    def identities(entries):
        return {(entry["action"], entry["제목"], entry["항목"], tuple(entry["path"]),
                 entry["locator"]["old"]["rows"][0], entry["locator"]["new"]["rows"][0]) for entry in entries}

    return extended if identities(baseline[0]) <= identities(extended[0]) else baseline


def comparison_with_layout(table, *, extend_body, shadow=False):
    by_row = {}
    for cell in table["cells"]:
        by_row.setdefault(cell["row"], []).append(cell)
    columns = next((cols for row in sorted(by_row)[:8]
                    if (cols := comparison_columns(by_row[row]))), None)
    if not columns:
        return None
    shared = {r: c[0]["text"] for r, c in by_row.items()
              if len(c) == 1 and c[0]["colSpan"] == table["cols"]}
    left, right = columns
    remarks = [c["col"] for row in sorted(by_row)[:8] for c in by_row[row]
               if right[0] < c["col"] < right[1] and compact(c["text"]) == "비고"]
    if remarks:
        right = right[0], min(remarks)
    dividers = []
    for row, cells in sorted(by_row.items()):
        headings = sorted((c for c in cells if heading_path([], c["text"])), key=lambda c: c["col"])
        if (len(headings) == 2 and headings[0]["col"] == left[0]
                and headings[0]["colSpan"] == headings[1]["col"] - left[0]
                and compact(headings[0]["text"]) == compact(headings[1]["text"])):
            dividers.append((row, headings[1]["col"]))
    old, failures_left, rows_left = side_rows(
        table, left, shared, [(row, (left[0], col)) for row, col in dividers], extend_body=extend_body, shadow=shadow)
    new, failures_right, rows_right = side_rows(
        table, right, shared, [(row, (col, right[1])) for row, col in dividers], extend_body=extend_body, shadow=shadow)
    issues = [{"reason": reason, "locator": locator(table, cells, row, row),
               "side": side}
              for side, failures in (("현행", failures_left), ("개정", failures_right))
              for row, cells, reason in failures]
    entries = []
    pairs = [(left, right) for left, current in enumerate(old) for right, revised in enumerate(new)
             if current["row"] < revised["end"] and revised["row"] < current["end"]]
    left_counts = Counter(left for left, _ in pairs)
    right_counts = Counter(right for _, right in pairs)
    accepted = [(left, right) for left, right in pairs
                if (left_counts[left] == 1 or old[left].get("marker") == "신설")
                and (right_counts[right] == 1 or new[right].get("marker") == "삭제")]
    accepted_left = {left for left, _ in accepted}
    accepted_right = {right for _, right in accepted}
    for left, current in enumerate(old):
        if left not in accepted_left:
            issues.append({"reason": "현행 행에 대응하는 개정 행이 없거나 여러 개임",
                           "locator": locator(table, current["cells"], current["row"], current["end"] - 1)})
    for left, right in accepted:
        current, revised = old[left], new[right]
        action = ("신설" if current.get("marker") == "신설" else
                  "삭제" if revised.get("marker") == "삭제" else "변경")
        previous = None if "marker" in current else current
        updated = None if "marker" in revised else revised
        target = (updated or previous or {}).copy()
        if previous and updated:
            for field in ("item", "title"):
                if SAME_LABEL.fullmatch(updated[field]):
                    target[field] = previous[field]
        cells = current["cells"] + revised["cells"]
        start, end = max(current["row"], revised["row"]), min(current["end"], revised["end"]) - 1
        span = locator(table, cells, start, end)
        if (not target or not target["path"]
                or (action != "신설" and not previous) or (action != "삭제" and not updated)
                or (previous and not previous["body"]) or (updated and not updated["body"])):
            issues.append({"reason": "경로·동작·본문을 확정할 수 없음", "locator": span})
            continue
        if any(OMISSION.search(record[field]) or SAME_LABEL.fullmatch(record[field])
               for record in (target, previous) if record for field in ("item", "title")):
            issues.append({"reason": "항목 또는 제목이 생략되어 식별할 수 없음", "locator": span})
            continue
        spans = ((current["row"], current["end"], failures_left),
                 (revised["row"], revised["end"], failures_right)) if shadow else (
                     (start, end + 1, failures_left + failures_right),)
        if any(first <= row < last for first, last, failures in spans for row, _, _ in failures):
            issues.append({"reason": "같은 행 범위에 판별하지 못한 셀이 있음", "locator": span})
            continue
        entries.append({
            "path": target["path"], "항목": normalize_punctuation(target["item"]),
            "제목": normalize_punctuation(target["title"]), "action": action,
            "old_text": "\n".join(previous["body"]) if previous else "",
            "new_text": "\n".join(updated["body"]) if updated else "",
            "old_identity": ({"path": previous["path"], "항목": normalize_punctuation(previous["item"]),
                              "제목": normalize_punctuation(previous["title"])} if previous else None),
            "locator": {"comparison": span,
                        "old": locator(table, current["cells"], current["row"], current["end"] - 1),
                        "new": locator(table, revised["cells"], revised["row"], revised["end"] - 1)},
        })
    for index, revised in enumerate(new):
        if index not in accepted_right:
            issues.append({"reason": "개정 행에 대응하는 현행 행이 없거나 여러 개임",
                           "locator": locator(table, revised["cells"], revised["row"], revised["end"] - 1)})
    parsed_rows = {row for entry in entries
                   for row in range(entry["locator"]["comparison"]["rows"][0],
                                    entry["locator"]["comparison"]["rows"][1] + 1)}
    data_rows = rows_left | rows_right
    return entries, issues, len(data_rows), len(data_rows & parsed_rows)


def instructions_from(text):
    start = AMENDMENT.search(text)
    if not start:
        return []
    text = text[start.end():]
    cutoff = COMPARISON.search(text)
    text = text[:cutoff.start()] if cutoff else text
    cutoff = ADDENDUM.search(text)
    text = text[:cutoff.start()] if cutoff else text
    return [{"ordinal": n, "text": text[begin:match.end()].strip()}
            for n, (begin, match) in enumerate(_instruction_spans(text), 1)]


def instruction_title(value):
    return re.sub(r"[^\w]|_", "", compact(value)).casefold()


def instruction_targets(instruction, entries):
    text = compact(instruction["text"])
    normalized = instruction_title(text)
    matches = [index for index, entry in enumerate(entries)
               if any(title in text or (len(key) >= 8 and key in normalized)
                      for identity in (entry, entry["old_identity"]) if identity
                      if (title := compact(identity["제목"]))
                      and (key := instruction_title(title)))]
    if matches:
        return matches
    action = next((value for value in ("신설", "삭제", "변경") if text.endswith(value + "한다.")), None)
    subject = instruction_title(text.rsplit("다음에", 1)[-1] if action == "신설" else text)
    matches = [
        index for index, entry in enumerate(entries)
        if (action is None and entry["action"] == "변경" or entry["action"] == action)
        and any(re.match(r"[가-힣]{1,2}\d", item) and len(item) >= 7 and item in subject
                for identity in (entry, entry["old_identity"]) if identity
                if (item := instruction_title(identity["항목"])))
    ]
    return matches if len(matches) == 1 else []


def _instruction_spans(text):
    begin = 0
    for match in INSTRUCTION.finditer(text):
        yield begin, match
        begin = match.end()


def effective_rules(text):
    start = AMENDMENT.search(text)
    if not start or not (addendum := ADDENDUM.search(text, start.end())):
        return []
    clauses = text[addendum.end():]
    end = COMPARISON.search(clauses)
    clauses = clauses[:end.start()] if end else clauses
    clauses = re.split(r"(?m)^\s*\[(?:별지|별표|별첨)", clauses, maxsplit=1)[0]
    rules = []
    begin = 0
    for match in EXPLICIT_START.finditer(clauses):
        scope = clauses[begin:match.start()].strip(" .\n")
        begin = match.end()
        closing = re.match(r"\s*한다\s*\.", clauses[begin:])
        if closing:
            begin += closing.end()
        try:
            effective = date(*map(int, match.groups())).strftime("%Y%m%d")
        except ValueError:
            continue
        rules.append({"effective": effective, "scope": scope,
                      "default": bool(re.fullmatch(r"이\s*고시는", scope))})
    return rules




def attach_operative_text(comparisons, tables, first_comparison):
    annex = {}
    for table in tables[:first_comparison]:
        header = [c for c in table["cells"] if c["row"] == 0]
        if not field_map(header, (0, table["cols"])):
            continue
        records, _, _ = side_rows(table, (0, table["cols"]), {})
        for row in records:
            if row.get("title") and row["body"]:
                annex.setdefault(compact(row["title"]), []).append((table, row))
    for entries, _, _, _ in comparisons:
        for entry in entries:
            candidates = annex.get(compact(entry["제목"]), [])
            if len(candidates) != 1 or not OMISSION.search(entry["new_text"]):
                continue
            table, row = candidates[0]
            if row["item"] and entry["항목"] and compact(row["item"]) != compact(entry["항목"]):
                continue
            body = "\n".join(row["body"])
            if not OMISSION.search(body):
                entry["operative_text"] = body
                entry["operative_locator"] = locator(table, row["cells"], row["row"], row["end"] - 1)


def analyze_attachment(path, attachment, *, shadow=False):
    fmt = attachment["format"]
    if fmt not in SUPPORTED:
        raise ExtractionError("지원하지 않는 첨부 형식")
    if fmt == "pdf":
        raw = extract_document(path, fmt)
        return instructions_from(raw), [], 0, effective_rules(raw)
    payload = _rhwp_json(path, "export-tables")
    tables = payload["tables"]
    if payload["tableCount"] != len(tables):
        raise ExtractionError("rhwp 표 개수가 일치하지 않습니다")
    structure = _rhwp_json(path, "export-structure")["structure"]
    paragraphs = structure.get("preamble", [])
    raw = "\n".join(paragraphs) if paragraphs else _extract_text_payload(path)
    comparison_tables = [(i, result) for i, table in enumerate(tables)
                         if (result := parse_comparison(table, shadow=shadow)) is not None]
    comparisons = [result for _, result in comparison_tables]
    if comparison_tables:
        attach_operative_text(comparisons, tables, comparison_tables[0][0])
    return instructions_from(raw), comparisons, len(tables), effective_rules(raw)
