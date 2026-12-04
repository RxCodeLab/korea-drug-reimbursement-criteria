from __future__ import annotations

import re
from collections import Counter, defaultdict
from itertools import zip_longest
from pathlib import Path
from typing import Iterable

from criteria_annex import parse_annex_entries
from criteria_constants import RE_PUMMYEONG
from documents import ExtractionError, RhwpVersionError, extract_document
from tables import llm_view, round_trip_error, table_grid, view_ranges, walk_tables as _walk_tables


def table_errors(document: dict) -> list[str]:
    errors = []
    notice = document["version"]["발령번호"]
    for entry in document["entries"]:
        body = entry["body"]
        source = entry.get("source_body", body)
        last = last_source = 0
        facts = {}
        expected_facts = Counter()
        roots = entry.get("tables", ())
        for table in _walk_tables(roots):
            if table.get("fallback") or table.get("grid_errors"):
                continue
            where = f"{notice}호 {entry['title']} 표 {table['index']}"
            view = table.get("view")
            if view is None:
                errors.append(f"{where}: 표 보기 정보가 없습니다")
                continue
            try:
                text = llm_view(table, entry["title"], view["heading"])
            except ValueError as exc:
                errors.append(f"{where}: 셀에서 사실 줄을 만들 수 없습니다 ({exc})")
                continue
            facts[text] = where
            if view["inline"]:
                expected_facts[text] += 1
            else:
                error = round_trip_error(table, text, entry["title"], view["heading"])
                if error:
                    errors.append(f"{where}: {error}")
        for text, where in facts.items():
            if text not in body:
                continue
            copies = sum(1 for _ in re.finditer(rf"^{re.escape(text)}$", body, re.MULTILINE))
            if copies > expected_facts[text]:
                errors.append(f"{where}: 같은 셀 내용의 사실 줄이 본문에 중복되었습니다")
        for table in view_ranges(roots):
            view = table["view"]
            start, end = view["start"], view["end"]
            where = f"{notice}호 {entry['title']} 표 {table['index']}"
            if not last <= start < end <= len(body) or (start and body[start - 1] != "\n") or (
                end < len(body) and body[end] != "\n"
            ):
                errors.append(f"{where}: LLM 표 범위가 잘못되었습니다")
                continue
            source_start, source_end = view.get("source_start", -1), view.get("source_end", -1)
            if (not last_source <= source_start < source_end <= len(source)
                    or source[last_source:source_start] != body[last:start]):
                errors.append(f"{where}: 표를 치환한 위치 밖의 본문이 원문과 다릅니다")
            last, last_source = end, source_end
            error = round_trip_error(table, body[start:end], entry["title"], view["heading"])
            if error:
                errors.append(f"{where}: {error}")
        if source[last_source:] != body[last:]:
            errors.append(f"{notice}호 {entry['title']}: 마지막 표 이후의 본문이 원문과 다릅니다")
    for attachment in document["attachments"]:
        ordinal = attachment["ordinal"]
        tables = [table for entry in document["entries"] if entry["attachment_ordinal"] == ordinal
                  for table in entry.get("tables", ())]
        unattached = attachment.get("unattached_tables", [])
        for table in unattached:
            errors.append(f"{notice}호 첨부 {ordinal}: 표 {table['index']}의 소속 항목을 찾지 못했습니다")
        tables.extend(unattached)
        ids = {table["index"] for table in tables}
        if len(tables) != len(ids) or len(tables) != attachment.get("table_count", 0):
            errors.append(f"{notice}호 첨부 {ordinal}: 원본 표 수와 정규화 표 수가 다릅니다")
        for table in _walk_tables(tables):
            where = f"{notice}호 첨부 {ordinal} 구역 {table['section']} 문단 {table['paragraph']} 표 {table['index']}"
            if table.get("fallback"):
                errors.append(f"{where}: 표 구조 복원 실패 ({table['fallback']})")
                continue
            _, grid_errors = table_grid(table)
            errors.extend(f"{where}: {error}" for error in grid_errors)
            if table["shape"] != "matrix":
                continue
            rows, columns = table["row_labels"], table["column_labels"]
            if not all(rows) or not all(columns) or len(rows) != len(set(rows)) or len(columns) != len(set(columns)):
                errors.append(f"{where}: 행 또는 열 라벨이 비어 있거나 중복되었습니다")
            if set(rows) != set(columns):
                errors.append(f"{where}: 행·열 라벨이 다릅니다 "
                              f"(행에만 {sorted(set(rows) - set(columns))}, 열에만 {sorted(set(columns) - set(rows))})")
            marks = {(pair["row_label"], pair["column_label"]): pair["mark"] for pair in table["pairs"]}
            labels = set(rows) & set(columns)
            for row, column in sorted({tuple(sorted(pair)) for pair in marks if set(pair) <= labels}):
                left, right = marks.get((row, column), ""), marks.get((column, row), "")
                if left != right:
                    errors.append(f"{where}: 비대칭 2제 셀 {row} + {column} ({left or '공란'} / {right or '공란'})")
    return errors


def _matrix_signature(entry: dict) -> tuple:
    return tuple(sorted(
        (tuple(sorted(table["row_labels"])), tuple(sorted(table["column_labels"])),
         tuple(sorted((pair["row_label"], pair["column_label"], pair["mark"]) for pair in table["pairs"])))
        for table in _walk_tables(entry.get("tables", ())) if table.get("shape") == "matrix"
    ))


def _notice_lists_change(document: dict, entry: dict) -> bool:
    title = re.sub(r"\s+", "", RE_PUMMYEONG.split(entry["title"])[0]).casefold()
    if not title:
        return False
    for notice in document["entries"]:
        if notice["action"] != "notice":
            continue
        text = re.sub(r"\s+", "", notice["body"]).casefold()
        text = re.split(r"변경대비표|신구대비표|부칙", text, maxsplit=1)[0]
        clauses = re.split(r"(신설|변경|개정|삭제)(?:하고|하며|한다|함)[.,]?", text)
        if any(title in clause for clause, action in zip(clauses[::2], clauses[1::2])
               if action in {"변경", "개정", "삭제"}):
            return True
    return False


def revision_matrix_errors(documents: Iterable[dict]) -> list[str]:
    revisions = defaultdict(list)
    for document in documents:
        for entry in document["entries"]:
            if entry["class_no"]:
                revisions[entry["block_identity"]].append((document, entry))
    errors = []
    for history in revisions.values():
        history.sort(key=lambda item: (item[0]["version"]["시행일자"], item[0]["version"]["행정규칙일련번호"]))
        for (earlier, previous), (later, current) in zip(history, history[1:]):
            if _matrix_signature(previous) != _matrix_signature(current) and not _notice_lists_change(later, current):
                errors.append(f"{earlier['version']['발령번호']}호 → {later['version']['발령번호']}호 "
                              f"{current['title']}: 고시에 변경이 명시되지 않은 표의 라벨·표시가 달라졌습니다")
    return errors


def verify_line_cells(record: dict, entries: list[dict]) -> None:
    ordinal = record["ordinal"]
    error = f"정규화 본문의 표·셀 위치가 올바르지 않습니다: 첨부 {ordinal}"
    catalog = record.get("cell_tables")
    if catalog is None and "cell_tables" not in record and not any("line_cells" in entry for entry in entries):
        return
    if record["format"] == "pdf" or not isinstance(catalog, list):
        raise ValueError(error)
    known = {}
    cell_count = 0
    for table in catalog:
        if not isinstance(table, list) or len(table) != 2:
            raise ValueError(error)
        path, coordinates = table
        if (not isinstance(path, list) or not path or any(type(index) is not int or index < 0 for index in path)
                or len(path) % 3 != 1 or not isinstance(coordinates, list)):
            raise ValueError(error)
        identity = tuple(path)
        if identity in known or (len(path) > 1 and tuple(path[-3:-1]) not in known.get(identity[:-3], ())):
            raise ValueError(error)
        cells = set()
        for cell in coordinates:
            if (not isinstance(cell, list) or len(cell) != 2
                    or any(type(index) is not int or index < 0 for index in cell) or tuple(cell) in cells):
                raise ValueError(error)
            cells.add(tuple(cell))
        known[identity] = cells
        cell_count += len(cells)
    for entry in entries:
        body = entry["body"]
        cells = entry.get("line_cells")
        if (not isinstance(cells, list) or len(cells) != (body.count("\n") + 1 if body else 0)
                or any(cell is not None and (type(cell) is not int or cell >= cell_count) for cell in cells)):
            raise ValueError(f"{error}, {entry['title']}")


def verify_attachment_cells(version_dir: Path, attachment: dict, record: dict, entries: list[dict], *, extract) -> None:
    ordinal = attachment["ordinal"]
    try:
        extracted = extract(version_dir / attachment["stored_name"], attachment["format"], annex=False)
    except RhwpVersionError:
        raise
    except ExtractionError as exc:
        raise ValueError(f"원본 첨부의 표·셀 위치를 다시 읽지 못했습니다: 첨부 {ordinal} ({exc})") from exc
    positions = getattr(extracted, "line_cells", None)
    mismatch = f"원본 첨부의 본문·표·셀 위치가 정규화 자료와 다릅니다: 첨부 {ordinal}"
    catalog = getattr(extracted, "cell_tables", None) if positions is not None else None
    if len(entries) != 1 or record.get("cell_tables") != catalog:
        raise ValueError(mismatch)
    entry = entries[0]
    stored_lines = entry["body"].split("\n")
    source_lines = extracted.split("\n")
    stored_positions = entry.get("line_cells")
    if (positions is None) != (stored_positions is None):
        raise ValueError(mismatch)
    if positions is not None and len(stored_lines) != len(stored_positions):
        raise ValueError(mismatch)
    stored = zip(stored_lines, [None] * len(stored_lines) if stored_positions is None else stored_positions)
    source = zip(source_lines, [None] * len(source_lines) if positions is None else positions)
    for line, (expected, actual) in enumerate(zip_longest(source, stored), 1):
        if actual != expected:
            raise ValueError(f"{mismatch}, 본문 {line}행")


def _verify_table_attachment(version_dir: Path, attachment: dict, record: dict, entries: list[dict], *, extract=extract_document) -> None:
    ordinal = attachment["ordinal"]
    expected = {}
    mismatch = f"첨부에서 다시 파싱한 별지 항목·본문·표가 정규화 자료와 다릅니다: 첨부 {ordinal}"
    try:
        text = extract(version_dir / attachment["stored_name"], attachment["format"], annex=True)
        source_count = len(getattr(text, "tables", ()))
        stored_count = record.get("table_count", 0)
        if type(stored_count) is not int or stored_count != source_count:
            raise ValueError(f"{mismatch} (원본 표 {source_count}개, 정규화 표 {stored_count}개)")
        expected_entries = parse_annex_entries(text, attachment, expected)
    except RhwpVersionError:
        raise
    except ExtractionError as exc:
        raise ValueError(f"별지 원본 첨부를 다시 파싱하지 못했습니다: 첨부 {ordinal} ({exc})") from exc
    if (entries != expected_entries or record.get("unattached_tables", []) != expected.get("unattached_tables", [])
            or record.get("cell_tables") != expected.get("cell_tables")):
        raise ValueError(mismatch)
