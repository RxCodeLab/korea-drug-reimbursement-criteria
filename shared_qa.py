from __future__ import annotations

import hashlib
import json
import re
from copy import deepcopy
from pathlib import Path

from common import DATA
from outline import heading_path
from tables import entry_views, llm_view, view_ranges, walk_tables


def load_records(path: Path = DATA / "shared_qa_blocks.json") -> list[dict]:
    try:
        records = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ValueError(f"공통 질의응답 확정 목록을 읽을 수 없습니다: {path}") from exc
    if not isinstance(records, list):
        raise ValueError(f"공통 질의응답 확정 목록은 배열이어야 합니다: {path}")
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
        "start": len(prefix), "source_start": len(source_prefix), "table_indices": [table["index"] for table in tables],
    })


def _plan_block(entries, record):
    owners = [entry for entry in entries if entry["title"] == record["owner_title"]]
    if len(owners) != 1:
        return None, "원본 기준을 하나로 특정할 수 없습니다"
    owner = owners[0]
    source = owner.get("source_body", owner["body"])
    heading = record["heading"]
    lines = source.split("\n")
    if lines.count(heading) != 1:
        return None, "원본 기준에 제목이 정확히 한 번 있어야 합니다"
    start = sum(len(line) + 1 for line in lines[:lines.index(heading)])
    if hashlib.sha256(source[start:].encode()).hexdigest() != record["block_sha256"]:
        return None, "블록의 SHA-256이 일치하지 않습니다"
    recipients = [entry for entry in entries if entry["title"] in record["recipient_titles"]]
    for title in record["recipient_titles"]:
        if sum(entry["title"] == title for entry in recipients) != 1:
            return None, f"수신 기준을 하나로 특정할 수 없습니다 ({title})"
    return (owner, source, start, recipients), ""


def apply_records(entries, records):
    failures = []
    plans = []
    for record in records:
        plan, error = _plan_block(entries, record)
        if error:
            failures.append((record["heading"], error))
        else:
            plans.append((record["heading"], *plan))

    copies = []
    for heading, owner, source, source_start, recipients in plans:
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
        copied_tables = [table for table in owner.get("tables", ()) if any(
            item["index"] in paths for item in walk_tables([table])
        )]
        copies.append((dict(owner), recipients, start, source_start, copied_tables))

    for owner, recipients, start, source_start, tables in copies:
        for recipient in recipients:
            _copy_block(owner, recipient, start, source_start, tables)
    return failures


def record_warnings(text, records, failures, notice, attachment):
    where = f"{notice}호 첨부 {attachment['ordinal']} ({attachment['stored_name']})"
    confirmed = {record["heading"] for record in records}
    lines = text.splitlines()
    lines.extend(line for table in walk_tables(item.table for item in getattr(text, "tables", ()))
                 for cell in table.get("cells", ()) for line in cell["text"].splitlines())
    headings = dict.fromkeys(line.strip() for line in lines if "질의응답" in line and line.strip() not in confirmed)
    return [
        *(f"{where} 「{heading}」: {error}" for heading, error in failures),
        *(f"{where} 「{heading}」: 미확정 질의응답이므로 확인이 필요합니다" for heading in headings),
    ]
