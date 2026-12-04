from __future__ import annotations

import hashlib
import json
import re
import shutil
import sqlite3
import sys
import tempfile
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path
from typing import Iterable

from class_names import resolve_class_headings
from common import (
    DATA, DB_PATH, RAW, has_credential_query, is_official_https_url, validate_credential_fields,
    validate_mfds_source, validate_notice_dates,
)
from documents import PARSER_VERSION, ExtractionError, RhwpVersionError, extract_document, normalize_punctuation
from tables import llm_view, round_trip_error, table_grid, view_ranges, walk_tables as _walk_tables
from fetch_mfds import CAUTIONS_PATH, EE, SCHEMA_VERSION, UD, DocSpec
from ingest import FTS_TABLE_SQL, RE_PUMMYEONG, _SCHEMA_VERSION, _fingerprint, norm_title, parse_annex_entries, select_renditions
from outline import entry_trees, render_text, walk_nodes

NORMALIZED = DATA / "normalized"
MFDS_ITEMS = DATA / "mfds" / "items"
MAX_TITLE_CHARS = 200
MAX_PRODUCT_LIST_TITLE_CHARS = 400
UNBALANCED_SOURCE_TITLES = frozenset({
    ("2100000232082", "c0804889354b803a880da007b8e0421922bed0638fdcd87657d88094484ac79f",
     "Valganciclovir 경구제 (품명: 발싸이트정450밀리그람 등, 발싸이트액제용분말))"),
})
RE_ITEM_HEADER_LINE = re.compile(r"^\[(\d{3}|일반원칙)\]$")
# Same marker as ingest.RE_ANNEX_START: a new annex, which must never be inside a criterion body.
RE_ANNEX_START = re.compile(r"^\[별지\s*\d*\]$")
REQUIRED_ROLES = {"annex", "notice"}
LINK_DOMAINS = {"source_url": "law.go.kr", "hira_url": "hira.or.kr"}


def digest(path: Path) -> tuple[int, str]:
    h = hashlib.sha256()
    size = 0
    with path.open("rb") as source:
        for block in iter(lambda: source.read(1024 * 1024), b""):
            size += len(block)
            h.update(block)
    return size, h.hexdigest()


def _validate_normalized_links(value: object) -> None:
    if isinstance(value, list):
        for child in value:
            _validate_normalized_links(child)
    if isinstance(value, dict):
        for field, child in value.items():
            if field not in LINK_DOMAINS:
                _validate_normalized_links(child)
                continue
            if not is_official_https_url(child, LINK_DOMAINS[field], subdomains=field == "source_url"):
                raise ValueError(f"정규화 문서의 {field} 링크가 허용된 HTTPS 주소가 아닙니다")


def _balanced_title(title: str) -> bool:
    stack: list[str] = []
    closing = {"(": ")", "[": "]"}
    for char in normalize_punctuation(title):
        if char in closing:
            stack.append(closing[char])
        elif char in closing.values() and (not stack or stack.pop() != char):
            return False
    return not stack


def entry_boundary_errors(document: dict) -> list[str]:
    """Boundary errors in one normalized document: body text in a title, or another item or annex in a body."""
    errors: list[str] = []
    entries = document["entries"]
    for entry in entries:
        title = entry["title"]
        if not entry["class_no"]:
            continue
        header_no = re.match(r"^\[(\d{3})\]", entry["class_header"])
        if header_no and header_no.group(1) != entry["class_no"]:
            errors.append(f"항목 분류번호 [{entry['class_no']}]와 분류 헤더 {entry['class_header'][:30]}가 다릅니다: {title[:60]}")
        sequence = document["version"]["행정규칙일련번호"]
        if not _balanced_title(title) and (sequence, entry["attachment_sha256"], title) not in UNBALANCED_SOURCE_TITLES:
            errors.append(f"항목 제목의 괄호가 맞지 않습니다: {title}")
        limit = MAX_TITLE_CHARS
        if len(RE_PUMMYEONG.findall(title)) >= 3 and title.endswith(")"):
            limit = MAX_PRODUCT_LIST_TITLE_CHARS
        if len(title) > limit:
            errors.append(f"항목 제목이 {limit}자를 넘습니다(본문이 제목에 섞임): {title[:60]}…")
        for line in entry.get("source_body", entry["body"]).split("\n"):
            if RE_ITEM_HEADER_LINE.fullmatch(line.strip()) or RE_ANNEX_START.fullmatch(line.strip()):
                errors.append(f"항목 본문에 다른 항목 헤더 {line.strip()}이 들어 있습니다: {title[:60]}")
                break
    entry_counts: dict[int, int] = {}
    for entry in entries:
        entry_counts[entry["attachment_ordinal"]] = entry_counts.get(entry["attachment_ordinal"], 0) + 1
    for attachment in document["attachments"]:
        if (attachment["role"] in REQUIRED_ROLES and attachment["parser_status"] == "complete"
                and not entry_counts.get(attachment["ordinal"])):
            errors.append(f"필수 첨부 {attachment['stored_name']}을(를) 파싱했다고 하지만 항목이 하나도 없습니다")
    return errors


def revision_title_errors(documents: Iterable[dict]) -> list[str]:
    groups: dict[str, list[tuple[str, str]]] = defaultdict(list)
    for document in documents:
        notice = document["version"]["발령번호"]
        for entry in document["entries"]:
            if entry["class_no"]:
                revision = (entry["title"], notice)
                groups[entry["block_identity"]].append(revision)
                key = norm_title(entry["class_no"], entry["title"])
                if key != entry["block_identity"]:
                    groups[key].append(revision)
    errors: set[str] = set()
    for revisions in groups.values():
        for title, notice in revisions:
            longer = next(((other, source) for other, source in revisions
                           if len(other) > len(title) and other.startswith(title)), None)
            if longer:
                other, source = longer
                errors.add(f"{notice}호 항목 제목이 같은 기준의 {source}호 제목 앞부분에서 끝납니다: {title} → {other}")
    return sorted(errors)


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


MFDS_PRODUCT_COLUMNS = (
    "item_seq", "item_name", "entp_name", "permit_date", "cancel_date", "status", "main_item_ingr",
    "main_item_ingr_eng", "edi_code", "atc_code", "source_url",
)


def _validate_mfds_date(value: str, *, legacy: bool = False) -> None:
    if legacy and re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
        value = value.replace("-", "")
    if not re.fullmatch(r"[0-9]{8}", value):
        raise ValueError("날짜는 YYYYMMDD 형식이어야 합니다")
    datetime.strptime(value, "%Y%m%d")


def _validate_mfds_timestamp(value: object) -> datetime:
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z", value):
        raise ValueError("관찰 시각은 UTC ISO 형식이어야 합니다")
    return datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ")


def _validate_mfds_revisions(item: dict, spec: DocSpec, label: str) -> None:
    revisions = item.get(spec.revisions, [])
    if not isinstance(revisions, list) or (spec is EE and not revisions):
        raise ValueError(f"{label} 이력 형식이 잘못되었습니다")
    if spec.fetched_at in item:
        _validate_mfds_timestamp(item[spec.fetched_at])
    seen: set[str] = set()
    for revision in revisions:
        if not isinstance(revision, dict) or not isinstance(revision.get(spec.text), str):
            raise ValueError(f"{label} 개정 형식이 잘못되었습니다")
        text = revision[spec.text]
        content_hash = revision["content_sha256"]
        if hashlib.sha256(text.encode("utf-8")).hexdigest() != content_hash:
            raise ValueError(f"{label} SHA-256이 일치하지 않습니다")
        if revision["revision_id"] != f"{item['item_seq']}-{content_hash[:8]}":
            raise ValueError("허가사항 개정 식별자가 일치하지 않습니다")
        if content_hash in seen:
            raise ValueError(f"같은 {label} 개정이 중복되었습니다")
        seen.add(content_hash)
        if not isinstance(revision[spec.doc_id], str):
            raise ValueError(f"{label} 문서 식별자 형식이 잘못되었습니다")
        first = _validate_mfds_timestamp(revision["first_observed_at"])
        last = _validate_mfds_timestamp(revision["last_observed_at"])
        if first > last:
            raise ValueError("관찰 시각의 순서가 올바르지 않습니다")
        if "official_revision_date" in revision:
            _validate_mfds_date(revision["official_revision_date"], legacy=spec is EE)
        validate_mfds_source(revision)


def read_mfds_item(path: Path) -> dict:
    item = json.loads(path.read_text(encoding="utf-8"))
    if (not isinstance(item, dict) or type(item.get("schema_version")) is not int
            or item["schema_version"] != SCHEMA_VERSION or item.get("complete") is not True):
        raise ValueError("식약처 품목 스키마가 일치하지 않습니다")
    for column in MFDS_PRODUCT_COLUMNS:
        if not isinstance(item.get(column), str):
            raise ValueError(f"식약처 품목 필드가 없거나 형식이 잘못되었습니다: {column}")
    if not re.fullmatch(r"[0-9]+", item["item_seq"]) or item["item_seq"] != path.stem:
        raise ValueError("파일명과 품목기준코드가 다릅니다")
    validate_mfds_source(item)
    for field in ("permit_date", "cancel_date"):
        if item[field]:
            _validate_mfds_date(item[field])
    _validate_mfds_revisions(item, EE, "효능·효과")
    _validate_mfds_revisions(item, UD, "용법·용량")
    validate_credential_fields(item)
    return item


def validate_mfds_items(items_dir: Path = MFDS_ITEMS) -> list[str]:
    errors: list[str] = []
    for path in sorted(items_dir.glob("*.json")):
        try:
            read_mfds_item(path)
        except (OSError, KeyError, TypeError, ValueError) as exc:
            errors.append(f"{path}: {exc}")
    return errors


def outline_checks(document: dict) -> tuple[list[str], list[str]]:
    errors, warnings = [], []
    seen = set()
    notice = document["version"]["발령번호"]
    for entry, tree in entry_trees(document):
        label = f"{notice}호 {entry['title']} (첨부 {entry['attachment_ordinal']})"
        if render_text(tree) != entry["body"]:
            errors.append(f"{label} 트리에서 본문을 줄 단위로 복원할 수 없습니다")
        for node in (tree, *walk_nodes(tree)):
            if node["id"] in seen:
                errors.append(f"{label} 트리 노드 ID가 중복됩니다: {node['id']}")
            seen.add(node["id"])
        for warning in tree["warnings"]:
            warnings.append(
                f"{label} {warning['previous_line']}→{warning['line']}행 "
                f"항목 번호 건너뜀 ({warning['type']}): "
                f"{warning['previous_marker']} → {warning['marker']}"
            )
    return errors, warnings


def _notice_list_errors(metas: dict[str, dict]) -> list[str]:
    path = DATA / "versions.json"
    errors = []
    try:
        versions = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(versions, list) or not versions:
            raise ValueError("고시 목록이 비어 있거나 형식에 맞지 않습니다")
        seen = set()
        for version in versions:
            sequence = version["행정규칙일련번호"]
            validate_notice_dates(version)
            if sequence in seen:
                errors.append(f"고시 목록의 일련번호가 중복되었습니다: {sequence}")
            seen.add(sequence)
            if sequence not in metas:
                errors.append(f"고시 목록의 원본 매니페스트가 없습니다: {sequence}")
            elif metas[sequence]["version"] != version:
                errors.append(f"고시 목록과 원본 매니페스트의 고시 정보가 다릅니다: {sequence}")
    except (OSError, KeyError, TypeError, ValueError) as exc:
        errors.append(f"고시 목록 {path}: {exc}")
    return errors


def _normalized_provenance(document: dict, meta: dict, version_dir: Path) -> None:
    if (document.get("schema_version") != _SCHEMA_VERSION or document.get("parser_version") != PARSER_VERSION
            or document.get("input_fingerprint") != _fingerprint(meta)):
        raise ValueError("정규화 문서의 출처 스키마, 파서 버전 또는 입력 지문이 일치하지 않습니다")
    source = {attachment["ordinal"]: attachment for attachment in meta["attachments"]}
    parsed = {attachment["ordinal"]: attachment for attachment in document["attachments"]}
    if len(parsed) != len(document["attachments"]) or any(type(ordinal) is not int for ordinal in parsed):
        raise ValueError("정규화 첨부파일 순번이 중복되었거나 잘못되었습니다")
    if set(source) != set(parsed):
        raise ValueError("첨부파일 출처 집합이 일치하지 않습니다")
    selected_ordinals = {attachment["ordinal"] for attachment in select_renditions(meta["attachments"], version_dir)}
    for ordinal, attachment in source.items():
        record = parsed[ordinal]
        if any(key not in record or record[key] != value for key, value in attachment.items()):
            raise ValueError(f"첨부파일 출처가 원본 매니페스트와 다릅니다: {ordinal}")
        selected = ordinal in selected_ordinals
        statuses = {"complete"} if selected else {"not_selected"}
        if selected and attachment["role"] not in REQUIRED_ROLES:
            statuses.add("failed")
        if (record.get("parser_version") != PARSER_VERSION or record.get("selected") is not selected
                or record.get("parser_status") not in statuses):
            raise ValueError(f"첨부파일의 출처 파싱 정보가 올바르지 않습니다: {ordinal}")
    entries_by_attachment = defaultdict(list)
    for entry in document["entries"]:
        ordinal = entry["attachment_ordinal"]
        if type(ordinal) is not int:
            raise ValueError("항목의 첨부파일 순번은 정수여야 합니다")
        attachment = parsed.get(ordinal)
        if (attachment is None or attachment["sha256"] != entry["attachment_sha256"]
                or attachment["parser_status"] != "complete"):
            raise ValueError("항목의 출처 정보가 일치하지 않습니다")
        entries_by_attachment[ordinal].append(entry)
    for ordinal, attachment in source.items():
        entries = entries_by_attachment[ordinal]
        record = parsed[ordinal]
        if ordinal in selected_ordinals and attachment["role"] == "annex":
            _verify_table_attachment(version_dir, attachment, record, entries)
        elif (record.get("table_count", 0) or record.get("unattached_tables")
              or any(entry.get("tables") or "source_body" in entry for entry in entries)):
            raise ValueError(f"선택된 별지 외 첨부에 정규화된 표 항목이 있습니다: 첨부 {ordinal}")


def _verify_table_attachment(version_dir: Path, attachment: dict, record: dict, entries: list[dict]) -> None:
    ordinal = attachment["ordinal"]
    expected = {}
    mismatch = f"첨부에서 다시 파싱한 표 항목 또는 본문·셀·치환 범위가 정규화 자료와 다릅니다: 첨부 {ordinal}"
    try:
        text = extract_document(version_dir / attachment["stored_name"], attachment["format"], annex=True)
        source_count = len(getattr(text, "tables", ()))
        stored_count = record.get("table_count", 0)
        if type(stored_count) is not int or stored_count != source_count:
            raise ValueError(f"{mismatch} (원본 표 {source_count}개, 정규화 표 {stored_count}개)")
        if not source_count and not record.get("unattached_tables") and not any(
            entry.get("tables") or "source_body" in entry for entry in entries
        ):
            return
        expected_entries = parse_annex_entries(text, attachment, expected)
    except RhwpVersionError:
        raise
    except ExtractionError as exc:
        raise ValueError(f"표 항목의 원본 첨부를 다시 파싱하지 못했습니다: 첨부 {ordinal} ({exc})") from exc
    if entries != expected_entries or record.get("unattached_tables", []) != expected.get("unattached_tables", []):
        raise ValueError(mismatch)


def read_mfds_cautions(path: Path) -> Iterable[dict]:
    seen: set[str] = set()
    with path.open(encoding="utf-8") as source:
        for number, line in enumerate(source, start=1):
            try:
                caution = json.loads(line)
                fields = ("item_seq", "text", "doc_id", "observed_at")
                if not isinstance(caution, dict) or any(not isinstance(caution.get(key), str) for key in fields):
                    raise ValueError("주의사항 필드가 없거나 형식이 잘못되었습니다")
                sequence = caution["item_seq"]
                if not re.fullmatch(r"[0-9]+", sequence) or sequence in seen:
                    raise ValueError("주의사항 품목기준코드가 잘못되었거나 중복되었습니다")
                _validate_mfds_timestamp(caution["observed_at"])
                validate_mfds_source(caution)
                seen.add(sequence)
            except (TypeError, ValueError) as exc:
                raise ValueError(f"{path}:{number}: {exc}") from None
            yield caution
    if not seen:
        raise ValueError(f"{path}: 주의사항 목록이 비어 있습니다")


def validate(*, outline_warnings: list[str] | None = None) -> list[str]:
    errors: list[str] = []
    metas: dict[str, dict] = {}
    source_dirs: dict[str, Path] = {}
    for meta_path in sorted(RAW.glob("*/meta.json")):
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
            if meta.get("schema_version") != 1 or meta.get("complete") is not True:
                raise ValueError("schema-v1 매니페스트 형식에 맞지 않습니다")
            version = meta["version"]
            validate_notice_dates(version)
            sequence = version["행정규칙일련번호"]
            if sequence in metas:
                raise ValueError(f"일련번호가 중복되었습니다: {sequence}")
            attachments = meta["attachments"]
            if not attachments:
                raise ValueError("첨부파일이 없습니다")
            ordinals: set[int] = set()
            for attachment in attachments:
                ordinal = attachment["ordinal"]
                if type(ordinal) is not int or ordinal in ordinals:
                    raise ValueError("첨부파일 순번이 중복되었거나 잘못되었습니다")
                ordinals.add(ordinal)
                if attachment.get("status") != "complete" or has_credential_query(attachment["source_url"]):
                    raise ValueError(f"안전하지 않거나 완료되지 않은 첨부파일입니다: {ordinal}")
                file_path = meta_path.parent / attachment["stored_name"]
                size, sha256 = digest(file_path)
                if size != attachment["size"] or sha256 != attachment["sha256"]:
                    raise ValueError(f"첨부파일 SHA-256이 일치하지 않습니다: {ordinal}")
            metas[sequence] = meta
            source_dirs[sequence] = meta_path.parent
        except (OSError, KeyError, TypeError, ValueError, json.JSONDecodeError) as exc:
            errors.append(f"{meta_path}: {exc}")

    errors.extend(_notice_list_errors(metas))
    normalized: dict[str, dict] = {}
    for path in sorted(NORMALIZED.glob("*.json")) if NORMALIZED.exists() else []:
        try:
            document = json.loads(path.read_text(encoding="utf-8"))
            validate_notice_dates(document["version"])
            sequence = document["version"]["행정규칙일련번호"]
            tree_errors, tree_warnings = outline_checks(document)
            errors.extend(f"{path}: {error}" for error in tree_errors)
            if outline_warnings is not None:
                outline_warnings.extend(tree_warnings)
            if sequence in normalized:
                raise ValueError(f"정규화 일련번호가 중복되었습니다: {sequence}")
            if document.get("complete") is not True or sequence not in metas:
                raise ValueError("원본이 없거나 내용이 온전하지 않은 정규화 문서입니다")
            if document["version"] != metas[sequence]["version"]:
                raise ValueError("정규화 문서의 고시 정보가 원본 매니페스트와 다릅니다")
            _validate_normalized_links(document)
            _normalized_provenance(document, metas[sequence], source_dirs[sequence])
            errors.extend(table_errors(document))
            boundary_errors = entry_boundary_errors(document)
            if boundary_errors:
                raise ValueError("; ".join(boundary_errors))
            normalized[sequence] = document
        except RhwpVersionError as exc:
            return [str(exc)]
        except (OSError, KeyError, TypeError, ValueError, json.JSONDecodeError) as exc:
            errors.append(f"{path}: {exc}")
    if set(metas) != set(normalized):
        missing = sorted(set(metas) - set(normalized))
        extra = sorted(set(normalized) - set(metas))
        errors.append(f"정규화 문서 범위가 일치하지 않습니다: 누락={missing} 추가={extra}")

    errors.extend(revision_title_errors(normalized.values()))
    errors.extend(revision_matrix_errors(normalized.values()))
    errors.extend(validate_mfds_items())
    if CAUTIONS_PATH.exists():
        try:
            for _ in read_mfds_cautions(CAUTIONS_PATH):
                pass
        except (OSError, ValueError) as exc:
            errors.append(str(exc))

    errors.extend(validate_database(normalized))
    notices = list(normalized.values())
    hira_rows, hira_errors = _published_hira_rows(notices, DATA)
    errors.extend(hira_errors)
    errors.extend(validate_class_names(notices, hira_rows, DATA / "drug_class_names.json"))
    return errors


def validate_hira_baselines(documents, data: Path | None = None, *, required: bool = False) -> list[str]:
    return _published_hira_rows(documents, DATA if data is None else data, required=required)[1]


def _published_hira_rows(documents, data: Path, *, required: bool = False) -> tuple[list[dict], list[str]]:
    try:
        from hira_drug_site import select_baselines

        rows, _ = select_baselines(documents, data, required=required)
    except (ImportError, OSError, KeyError, TypeError, ValueError) as exc:
        return [], [f"HIRA 단독 기준 검증 실패: {exc}"]
    return rows, []


def validate_class_names(notices: list[dict], hira_rows: list[dict], path: Path) -> list[str]:
    try:
        table = json.loads(path.read_text(encoding="utf-8"))
        source, names = table["source"], table["names"]
    except (OSError, KeyError, TypeError, ValueError) as exc:
        return [f"{path}: 분류명 표를 읽을 수 없습니다: {exc}"]

    errors = []
    for field in ("title", "issuer", "rule", "effective", "url"):
        value = source.get(field) if isinstance(source, dict) else None
        if not isinstance(value, str) or not value.strip():
            errors.append(f"{path}: 분류명 표 출처 필드 누락 또는 오류 [{field}]")
    if not isinstance(names, dict):
        return errors + [f"{path}: 분류명 표 names는 객체여야 합니다"]

    table_names = {}
    for number, name in names.items():
        if not re.fullmatch(r"[0-9]{3}", number):
            errors.append(f"{path}: 분류명 표 키는 세 자리 숫자여야 합니다 [{number}]")
        elif not isinstance(name, str) or not name.strip():
            errors.append(f"{path}: 분류명 표에 이름이 없습니다 [{number}]")
        else:
            table_names[number] = name

    headings = resolve_class_headings(notices, table_names)
    numbers = {entry["class_no"] for notice in notices for entry in notice["entries"]}
    numbers.update(row["class_no"] for row in hira_rows)
    errors.extend(f"공개 급여기준의 분류명이 없습니다 [{number}]" for number in sorted(numbers)
                  if re.fullmatch(r"[0-9]{3}", number) and number not in headings)
    return errors


def validate_database(normalized: dict[str, dict]) -> list[str]:
    if not DB_PATH.is_file():
        return [f"데이터베이스가 없습니다: {DB_PATH}"]
    expected_versions = {sequence: document["version"] for sequence, document in normalized.items()}
    expected_entries = sum(len(document["entries"]) for document in normalized.values())
    expected_rows = {
        (sequence, entry["attachment_ordinal"], entry["block_identity"], entry["action"], entry.get("row_ordinal", 1)):
        (entry["body"], entry["title"])
        for sequence, document in normalized.items()
        for entry in document["entries"]
    }
    errors: list[str] = []
    if len(expected_rows) != expected_entries:
        errors.append("정규화 항목 식별자(일련번호, 첨부 순번, block_identity, 조치, 행 순번)가 중복됩니다")
    try:
        with tempfile.TemporaryDirectory(prefix="verify-db-") as scratch:
            copy = Path(scratch) / DB_PATH.name
            shutil.copyfile(DB_PATH, copy)
            errors.extend(_check_database_copy(copy, expected_versions, expected_rows))
    except (OSError, sqlite3.Error) as exc:
        errors.append(f"SQLite 검증 실패: {exc}")
    return errors


def _fts_definition(sql: str) -> tuple[list[str], dict[str, str]] | None:
    match = re.fullmatch(
        r'CREATE\s+VIRTUAL\s+TABLE\s+(?:fts|"fts"|`fts`|\[fts\])\s+USING\s+fts5\s*\((.*)\)',
        sql, re.IGNORECASE | re.DOTALL,
    )
    if not match:
        return None
    columns: list[str] = []
    options: dict[str, str] = {}
    for argument in match[1].split(","):
        name, equals, value = argument.partition("=")
        name = name.strip()
        if not equals:
            if name.startswith("[") and name.endswith("]"):
                name = name[1:-1]
            elif name.startswith(("'", '"', "`")) and name.endswith(name[0]):
                quote = name[0]
                name = name[1:-1].replace(quote * 2, quote)
            columns.append(name.casefold())
            continue
        name = name.casefold()
        if name in options:
            return None
        value = value.strip()
        if value.startswith(("'", '"')) and value.endswith(value[0]):
            value = value[1:-1]
        options[name] = " ".join(value.split()) if name == "tokenize" else value
    return columns, options


def _check_database_copy(
    path: Path, expected_versions: dict[str, dict],
    expected_rows: dict[tuple[str, int, str, str, int], tuple[str, str]],
) -> list[str]:
    errors: list[str] = []
    con = sqlite3.connect(path)
    try:
        integrity = con.execute("PRAGMA integrity_check").fetchone()[0]
        if integrity != "ok":
            errors.append(f"SQLite integrity_check 결과: {integrity}")
        foreign_keys = con.execute("PRAGMA foreign_key_check").fetchall()
        if foreign_keys:
            errors.append(f"SQLite foreign_key_check 결과: {foreign_keys[:5]}")
        version_fields = ("발령번호", "발령일자", "시행일자", "행정규칙명")
        version_rows = con.execute("SELECT 일련번호, 발령번호, 발령일자, 효력일, 행정규칙명 FROM versions").fetchall()
        stored_versions = {sequence: values for sequence, *values in version_rows}
        if len(version_rows) != len(expected_versions) or stored_versions.keys() != expected_versions.keys():
            missing = sorted(expected_versions.keys() - stored_versions.keys())[:3]
            extra = sorted(stored_versions.keys() - expected_versions.keys(), key=str)[:3]
            errors.append(
                f"SQLite 고시 {len(version_rows)}개가 정규화 고시 {len(expected_versions)}개와 일치하지 않습니다"
                f" (누락 예={missing} 추가 예={extra})"
            )
        for sequence in sorted(stored_versions.keys() & expected_versions.keys()):
            expected = expected_versions[sequence]
            different_fields = [field for field, actual in zip(version_fields, stored_versions[sequence])
                                if actual != expected.get(field)]
            if different_fields:
                errors.append(f"SQLite 고시 정보가 정규화 문서와 다릅니다: {sequence} ({', '.join(different_fields)})")
        entry_count = con.execute("SELECT count(*) FROM entries").fetchone()[0]
        wrong_owner_count = con.execute(
            "SELECT count(*) FROM entries e JOIN attachments a ON a.attachment_id = e.attachment_id "
            "WHERE a.ver_id <> e.ver_id"
        ).fetchone()[0]
        if wrong_owner_count:
            errors.append(f"SQLite 항목 {wrong_owner_count}개의 고시와 첨부파일의 고시가 다릅니다")
        rows = con.execute(
            "SELECT v.일련번호, a.ordinal, e.block_identity, e.action, e.row_ordinal, e.body, e.title FROM entries e "
            "JOIN versions v ON v.ver_id = e.ver_id "
            "JOIN attachments a ON a.attachment_id = e.attachment_id AND a.ver_id = e.ver_id"
        ).fetchall()
        stored_rows = {(sequence, ordinal, identity, action, row_ordinal): (body, title)
                       for sequence, ordinal, identity, action, row_ordinal, body, title in rows}
        if (entry_count != len(expected_rows) or len(rows) != len(stored_rows)
                or stored_rows.keys() != expected_rows.keys()):
            missing = sorted({key[:3] for key in expected_rows.keys() - stored_rows.keys()})[:3]
            extra = sorted({key[:3] for key in stored_rows.keys() - expected_rows.keys()})[:3]
            errors.append(
                f"SQLite 항목 {entry_count}개가 정규화 항목 {len(expected_rows)}개와 일치하지 않습니다"
                f" (식별자, action 또는 행 순번 불일치: 누락 예={missing} 추가 예={extra})"
            )
        for key in sorted(stored_rows.keys() & expected_rows.keys()):
            different_fields = [field for field, actual, expected in zip(("body", "title"), stored_rows[key], expected_rows[key])
                                if actual != expected]
            if different_fields:
                errors.append(f"SQLite 항목의 내용이 정규화 문서와 다릅니다: {key[:3]} ({', '.join(different_fields)})")
        fts_schema = con.execute("SELECT sql FROM sqlite_schema WHERE type = 'table' AND name = 'fts'").fetchone()
        if not fts_schema or not fts_schema[0] or _fts_definition(fts_schema[0]) != _fts_definition(FTS_TABLE_SQL):
            errors.append("FTS 스키마가 게시용 외부 콘텐츠 색인 정의와 일치하지 않습니다")
        else:
            try:
                con.execute("INSERT INTO fts(fts, rank) VALUES('integrity-check', 1)")
            except sqlite3.Error as exc:
                errors.append(f"FTS 색인 검증 실패: {exc}")
    finally:
        con.close()
    return errors


def main() -> None:
    warnings: list[str] = []
    errors = validate(outline_warnings=warnings)
    for warning in warnings:
        print(f"[경고] {warning}", file=sys.stderr)
    if errors:
        for error in errors:
            print(f"[오류] {error}", file=sys.stderr)
        raise SystemExit(f"검증에서 오류 {len(errors)}건이 발생했습니다")
    print("검증을 통과했습니다")


if __name__ == "__main__":
    main()
