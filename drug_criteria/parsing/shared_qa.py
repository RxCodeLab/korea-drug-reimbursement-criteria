from __future__ import annotations

import hashlib
import json
import re
from copy import deepcopy
from pathlib import Path

from drug_criteria.infra.common import DATA
from drug_criteria.parsing.outline import heading_path
from drug_criteria.parsing.tables import entry_views, resolve_entry_views, view_ranges, walk_tables
from drug_criteria.contracts.text_normalization import normalize_punctuation


def load_records(path: Path = DATA / "shared_qa_blocks.json") -> list[dict]:
    try:
        records = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ValueError(f"공통 질의응답 확정 목록을 읽을 수 없습니다: {path}") from exc
    if not isinstance(records, list):
        raise ValueError(f"공통 질의응답 확정 목록은 배열이어야 합니다: {path}")
    seen = set()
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
        keys = {
            ("heading", record["heading"]): "고시·첨부·제목이 같은 확정 기록이 중복되었습니다",
            **{("copy", record["block_sha256"], title): f"같은 블록을 같은 수신 기준에 복사하는 기록이 중복되었습니다 ({title})"
               for title in titles},
            ("owner", record["owner_title"]): "고시·첨부·원본 기준이 같아 확정 블록이 겹칩니다",
        }
        for key, message in keys.items():
            if (*attachment, *key) in seen:
                raise ValueError(f"{where}에서 {message}")
            seen.add((*attachment, *key))
    return records


def attachment_records(records, notice, attachment):
    return [record for record in records if attachment["role"] == "annex"
            and (record["notice_number"], record["attachment_ordinal"], record["attachment_sha256"])
            == (notice, attachment["ordinal"], attachment["sha256"])]


def _copy_block(owner, recipient, start, source_start, selected, resolved, paths):
    body = recipient["body"]
    source = recipient.get("source_body", body)
    prefix = body + "\n" if body else ""
    source_prefix = source + "\n" if source else ""
    tables, placed = deepcopy((selected, [
        (left - source_start, right - source_start, table, heading)
        for left, right, table, heading in resolved[1] if left >= source_start
    ]))
    block = owner.get("source_body", owner["body"])[source_start:]
    rendered, tables = entry_views(block, recipient["title"], tables, heading_path, paths=paths, resolved=(tables, placed))
    for table in walk_tables(tables):
        view = table["view"]
        for key, offset in (("start", len(prefix)), ("end", len(prefix)),
                            ("source_start", len(source_prefix)), ("source_end", len(source_prefix))):
            view[key] += offset
        view["source_title"] = owner["title"]
    if tables:
        recipient["tables"] = [*recipient.get("tables", ()), *tables]
    recipient["body"] = prefix + rendered
    if source_prefix + block != recipient["body"]:
        recipient["source_body"] = source_prefix + block
    if "line_cells" in owner:
        first = owner["body"].count("\n", 0, start)
        recipient["line_cells"] = recipient["line_cells"] + owner["line_cells"][first:]
    recipient.setdefault("shared_qa", []).append({
        "attachment_ordinal": owner["attachment_ordinal"], "attachment_sha256": owner["attachment_sha256"],
        "block_identity": owner["block_identity"], "action": owner["action"], "row_ordinal": owner.get("row_ordinal", 1),
        "start": len(prefix), "source_start": len(source_prefix), "table_indices": [table["index"] for table in walk_tables(tables)],
    })


def _unique_line(lines, span, heading):
    matches = [i for i in range(*span) if lines[i] == heading]
    return matches[0] if len(matches) == 1 else None


def _plan_block(entries, record, lines, page, ranges, page_ranges, placements):
    owners = [entry for entry in entries if entry.get("class_no") and entry["title"] == record["owner_title"]]
    if len(owners) != 1:
        raise ValueError("원본 기준을 하나로 특정할 수 없습니다")
    owner = owners[0]
    heading, indices = record["heading"], record["table_indices"]
    body = owner["body"]
    body_lines = body.split("\n")
    body_line = _unique_line(body_lines, (0, len(body_lines)), heading)
    first, end = ranges.get(id(owner), (0, 0))
    line = _unique_line(lines, (first, end), heading)
    page_line = _unique_line(page, page_ranges.get(id(owner), (0, 0)), heading)
    if body_line is None or line is None or (page != [""] and page_line is None):
        raise ValueError("구조 추출과 조판 본문의 원본 기준에 제목이 정확히 한 번씩 있어야 합니다")
    start = sum(len(part) + 1 for part in body_lines[:body_line])
    if hashlib.sha256(body[start:].encode()).hexdigest() != record["block_sha256"]:
        raise ValueError("블록의 SHA-256이 일치하지 않습니다")
    recipients = [entry for entry in entries if entry.get("class_no") and entry["title"] in record["recipient_titles"]]
    for title in record["recipient_titles"]:
        if sum(entry["title"] == title for entry in recipients) != 1:
            raise ValueError(f"수신 기준을 하나로 특정할 수 없습니다 ({title})")

    tables, placed = resolve_entry_views(body, owner.get("tables", []), heading_path)
    inline = {table["index"]: left for left, _, table, _ in placed}
    owned = [table["index"] for table in walk_tables(tables)]
    for index in indices:
        if owned.count(index) != 1:
            raise ValueError(f"원본 기준에서 표 {index}번을 하나로 특정할 수 없습니다")
        if index not in inline:
            raise ValueError(f"표 {index}번이 원본 기준 본문에 삽입되지 않았습니다")
        if inline[index] < start:
            raise ValueError(f"표 {index}번이 확정 블록 범위 안에 있지 않습니다")
    if [table["index"] for _, right, table, _ in placed if right > start] != indices:
        raise ValueError(f"확정 블록의 본문 표 목록 또는 순서가 일치하지 않습니다 ({indices})")
    for placement in placements:
        if placement.start < end and placement.end > line:
            for table in walk_tables([placement.table]):
                if table["index"] not in indices:
                    raise ValueError(f"확정 블록 범위에 목록에 없는 표가 있습니다 ({table['index']}번)")
    selected = [table for table in tables if table["index"] in indices]
    if [table["index"] for table in walk_tables(selected)] != indices:
        raise ValueError("복사할 상위 표 또는 하위 표의 목록이나 순서가 일치하지 않습니다")
    paths = {}
    for table in walk_tables(selected):
        label = min(table["cells"], key=lambda cell: (cell["row"], cell["col"]))["text"].split("\n")[0].strip()
        paths[table["index"]] = f"{heading} > {label}" if label and label != heading else heading
    return owner, recipients, start, selected, (tables, placed), paths, line, page_line


def plan_blocks(text, entries, records, ranges, page_ranges, notice, attachment, warnings):
    if not records and warnings is None:
        return []
    lines, page = ([line.strip() for line in normalize_punctuation(source).split("\n")]
                   for source in (text, getattr(text, "page_text", "")))
    placements = getattr(text, "tables", ())
    cells = [(item, table["index"], line.strip()) for item in placements for table in walk_tables([item.table])
             for cell in table.get("cells", ()) for line in cell["text"].splitlines() if "질의응답" in line]
    plans, messages = [], []
    confirmed_lines, confirmed_page, confirmed_cells = set(), set(), set()
    for record in records:
        heading = record["heading"]
        try:
            *plan, line, page_line = _plan_block(entries, record, lines, page, ranges, page_ranges, placements)
        except ValueError as exc:
            messages.append(f"「{heading}」: {exc}")
            continue
        plans.append(plan)
        _, _, start, _, resolved, _ = plan
        confirmed_lines.add(line)
        confirmed_page.add(page_line)
        heading_tables = {table["index"] for left, _, table, _ in resolved[1] if left == start}
        matches = [i for i, (item, index, label) in enumerate(cells)
                   if index in heading_tables and item.start <= line < item.end and label == heading]
        if len(matches) == 1:
            confirmed_cells.add(matches[0])
    if warnings is not None:
        where = f"{notice}호 첨부 {attachment['ordinal']} ({attachment['stored_name']})"
        for source, confirmed in ((lines, confirmed_lines), (page, confirmed_page),
                                  ([label for _, _, label in cells], confirmed_cells)):
            messages.extend(f"「{line}」: 미확정 질의응답이므로 확인이 필요합니다"
                            for i, line in enumerate(source) if "질의응답" in line and i not in confirmed)
        warnings.extend(f"{where} {message}" for message in dict.fromkeys(messages))
    return plans


def copy_blocks(plans):
    snapshots = []
    for owner, recipients, source_start, tables, resolved, paths in plans:
        start = source_start
        for table in view_ranges(owner.get("tables", ())):
            view = table["view"]
            if view["source_start"] >= source_start:
                break
            start = view["end"] + source_start - view["source_end"]
        snapshots.append((dict(owner), recipients, start, source_start, tables, resolved, paths))
    for owner, recipients, *block in snapshots:
        for recipient in recipients:
            _copy_block(owner, recipient, *block)
