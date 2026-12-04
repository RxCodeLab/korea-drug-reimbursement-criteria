from __future__ import annotations

import hashlib
import json
import re
from copy import deepcopy
from pathlib import Path

from common import DATA
from outline import heading_path
from tables import entry_views, llm_view, view_ranges, walk_tables
from text_normalization import normalize_punctuation


def load_records(path: Path = DATA / "shared_qa_blocks.json") -> list[dict]:
    try:
        records = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ValueError(f"공통 질의응답 확정 목록을 읽을 수 없습니다: {path}") from exc
    if not isinstance(records, list):
        raise ValueError(f"공통 질의응답 확정 목록은 배열이어야 합니다: {path}")
    headings = set()
    copies = set()
    for number, record in enumerate(records, 1):
        where = f"공통 질의응답 확정 목록 {path}의 {number}번 항목"
        if not isinstance(record, dict):
            raise ValueError(f"{where}은(는) 객체여야 합니다")
        for field in ("notice_number", "owner_title", "heading", "attachment_sha256", "block_sha256"):
            value = record.get(field)
            if not isinstance(value, str) or not value.strip() or len(value.splitlines()) != 1:
                raise ValueError(f"{where}에 올바른 {field} 값이 필요합니다")
            if field.endswith("sha256") and not re.fullmatch(r"[0-9a-f]{64}", value):
                raise ValueError(f"{where}의 {field} 값이 SHA-256 형식에 맞지 않습니다")
        ordinal, titles = record.get("attachment_ordinal"), record.get("recipient_titles")
        if type(ordinal) is not int or ordinal < 1:
            raise ValueError(f"{where}에 올바른 attachment_ordinal 값이 필요합니다")
        if (not isinstance(titles, list) or not titles
                or any(not isinstance(title, str) or not title.strip() for title in titles)
                or len(set(titles)) != len(titles) or record["owner_title"] in titles):
            raise ValueError(f"{where}에 올바른 recipient_titles 값이 필요합니다")
        indices = record.get("table_indices")
        if (not isinstance(indices, list) or any(type(index) is not int or index < 0 for index in indices)
                or len(set(indices)) != len(indices)):
            raise ValueError(f"{where}에 올바른 table_indices 값이 필요합니다")
        attachment = record["notice_number"], ordinal, record["attachment_sha256"]
        heading = (*attachment, record["heading"])
        if heading in headings:
            raise ValueError(f"{where}의 고시·첨부·제목이 같은 확정 기록이 중복되었습니다")
        headings.add(heading)
        for title in titles:
            copy = (*attachment, record["block_sha256"], title)
            if copy in copies:
                raise ValueError(f"{where}에서 같은 블록을 같은 수신 기준에 복사하는 기록이 중복되었습니다 ({title})")
            copies.add(copy)
    return records


def attachment_records(records, notice, attachment):
    return [record for record in records if attachment["role"] == "annex"
            and (record["notice_number"], record["attachment_ordinal"], record["attachment_sha256"])
            == (notice, attachment["ordinal"], attachment["sha256"])]


def _copy_block(owner, recipient, start, source_start, tables):
    body = recipient["body"]
    source = recipient.get("source_body", body)
    prefix = body + ("\n" if body else "")
    source_prefix = source + ("\n" if source else "")
    tables = deepcopy(tables)
    pieces = []
    offset = start
    shift = len(prefix) - start
    for table in view_ranges(tables):
        view = table["view"]
        pieces.append(owner["body"][offset:view["start"]])
        rendered = llm_view(table, recipient["title"], view["heading"])
        pieces.append(rendered)
        offset = view["end"]
        view["start"] += shift
        view["end"] = view["start"] + len(rendered)
        shift = view["end"] - offset
        for key in ("source_start", "source_end"):
            view[key] += len(source_prefix) - source_start
    for table in walk_tables(tables):
        if view := table.get("view"):
            view["source_title"] = owner["title"]
    if tables:
        recipient["tables"] = [*recipient.get("tables", ()), *tables]
    pieces.append(owner["body"][offset:])
    recipient["body"] = prefix + "".join(pieces)
    source = source_prefix + owner.get("source_body", owner["body"])[source_start:]
    if source != recipient["body"]:
        recipient["source_body"] = source
    if "line_cells" in owner:
        first = owner["body"].count("\n", 0, start)
        recipient["line_cells"] = recipient["line_cells"] + owner["line_cells"][first:]
    recipient.setdefault("shared_qa", []).append({
        "attachment_ordinal": owner["attachment_ordinal"], "attachment_sha256": owner["attachment_sha256"],
        "block_identity": owner["block_identity"], "action": owner["action"], "row_ordinal": owner.get("row_ordinal", 1),
        "start": len(prefix), "source_start": len(source_prefix), "table_indices": [table["index"] for table in walk_tables(tables)],
    })


def _heading_start(source, heading):
    lines = source.split("\n")
    if lines.count(heading) == 1:
        return sum(len(line) + 1 for line in lines[:lines.index(heading)])
    return None


def _heading_line(lines, span, heading):
    first, end = span
    matches = [i for i in range(first, end) if lines[i].strip() == heading]
    return matches[0] if len(matches) == 1 else None


def _plan_block(entries, record, text, source_ranges):
    owners = [(i, entry) for i, entry in enumerate(entries) if entry["title"] == record["owner_title"]]
    if len(owners) != 1:
        return None, "원본 기준을 하나로 특정할 수 없습니다"
    owner_index, owner = owners[0]
    source = owner.get("source_body", owner["body"])
    heading = record["heading"]
    start = _heading_start(source, heading)
    if start is None:
        return None, "원본 기준에 제목이 정확히 한 번 있어야 합니다"
    if hashlib.sha256(source[start:].encode()).hexdigest() != record["block_sha256"]:
        return None, "블록의 SHA-256이 일치하지 않습니다"
    recipients = [entry for entry in entries if entry["title"] in record["recipient_titles"]]
    for title in record["recipient_titles"]:
        if sum(entry["title"] == title for entry in recipients) != 1:
            return None, f"수신 기준을 하나로 특정할 수 없습니다 ({title})"
    tables = owner.get("tables", [])
    indices = record["table_indices"]
    owned = list(walk_tables(tables))
    for index in indices:
        matches = [table for table in owned if table["index"] == index]
        if len(matches) != 1:
            return None, f"원본 기준에서 표 {index}번을 하나로 특정할 수 없습니다"
        view = matches[0].get("view", {})
        if view.get("inline") is not True:
            return None, f"표 {index}번이 원본 기준 본문에 삽입되지 않았습니다"
        if not start <= view["source_start"] < view["source_end"] <= len(source):
            return None, f"표 {index}번이 확정 블록 범위 안에 있지 않습니다"
    inline = view_ranges(tables)
    if [table["index"] for table in inline if table["view"]["source_end"] > start] != indices:
        return None, f"확정 블록의 본문 표 목록 또는 순서가 일치하지 않습니다 ({indices})"
    if span := source_ranges.get(owner_index):
        lines = normalize_punctuation(text).split("\n")
        heading_line = _heading_line(lines, span, heading)
        if heading_line is not None:
            for placement in getattr(text, "tables", ()):
                if placement.start < span[1] and placement.end > heading_line and placement.table["index"] not in indices:
                    return None, f"확정 블록 범위에 목록에 없는 표가 있습니다 ({placement.table['index']}번)"
    selected = [table for table in tables if any(item["index"] in indices for item in walk_tables([table]))]
    if [table["index"] for table in walk_tables(selected)] != indices:
        return None, "복사할 상위 표 또는 하위 표의 목록이나 순서가 일치하지 않습니다"
    return (owner, source, start, recipients, selected), ""


def apply_records(entries, records, *, text="", source_ranges=None):
    failures = []
    plans = []
    for record in records:
        plan, error = _plan_block(entries, record, text, source_ranges or {})
        if error:
            failures.append((record["heading"], error))
        else:
            plans.append((record["heading"], *plan))

    copies = []
    for heading, owner, source, source_start, recipients, selected in plans:
        tables = owner.get("tables", [])
        paths = {}
        earlier_paths = {}
        start = source_start
        for table in view_ranges(tables):
            view = table["view"]
            if view["source_start"] < source_start:
                start = view["end"] + source_start - view["source_end"]
                earlier_paths[table["index"]] = view["heading"]
                continue
            label = min(table["cells"], key=lambda cell: (cell["row"], cell["col"]))["text"].split("\n")[0].strip()
            paths[table["index"]] = f"{heading} > {label}" if label and label != heading else heading
        if paths:
            owner["body"], owner["tables"] = entry_views(
                source, owner["title"], tables, heading_path, paths=earlier_paths | paths,
            )
            if owner["body"] != source:
                owner["source_body"] = source
        selected_indices = {table["index"] for table in selected}
        copied_tables = [table for table in owner.get("tables", ()) if table["index"] in selected_indices]
        copies.append((dict(owner), recipients, start, source_start, copied_tables))

    for owner, recipients, start, source_start, tables in copies:
        for recipient in recipients:
            _copy_block(owner, recipient, start, source_start, tables)
    return failures


def record_warnings(text, records, failures, notice, attachment, *, entries=(), source_ranges=None):
    where = f"{notice}호 첨부 {attachment['ordinal']} ({attachment['stored_name']})"
    lines = normalize_punctuation(text).split("\n")
    placements = list(getattr(text, "tables", ()))
    cells = [(placement, table["index"], cell["row"], cell["col"], i, line.strip())
             for placement in placements for table in walk_tables([placement.table])
             for cell in table.get("cells", ()) for i, line in enumerate(cell["text"].splitlines())
             if "질의응답" in line]
    confirmed_lines = set()
    confirmed_cells = set()
    for record in records:
        owners = [(i, entry) for i, entry in enumerate(entries) if entry["title"] == record["owner_title"]]
        if len(owners) != 1:
            continue
        i, owner = owners[0]
        span = (source_ranges or {}).get(i)
        heading = record["heading"]
        start = _heading_start(owner.get("source_body", owner["body"]), heading)
        if span is None or start is None:
            continue
        line = _heading_line(lines, span, heading)
        if line is None:
            continue
        confirmed_lines.add(line)
        heading_tables = {table["index"] for table in view_ranges(owner.get("tables", ()))
                          if table["view"]["source_start"] == start}
        matches = [(index, row, col, part) for placement, index, row, col, part, label in cells
                   if index in heading_tables and placement.start <= line < placement.end and label == heading]
        if len(matches) == 1:
            confirmed_cells.add(matches[0])
    headings = [line.strip() for i, line in enumerate(lines) if "질의응답" in line and i not in confirmed_lines]
    headings.extend(label for _, index, row, col, part, label in cells
                    if (index, row, col, part) not in confirmed_cells)
    return [
        *(f"{where} 「{heading}」: {error}" for heading, error in failures),
        *(f"{where} 「{heading}」: 미확정 질의응답이므로 확인이 필요합니다" for heading in headings),
    ]
