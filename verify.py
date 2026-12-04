from __future__ import annotations

import hashlib
import json
import re
import shutil
import sqlite3
import sys
import tempfile
from collections import defaultdict
from datetime import datetime
from pathlib import Path
from typing import Iterable

from common import DATA, DB_PATH, RAW, has_credential_query, validate_notice_dates
from documents import PARSER_VERSION, normalize_punctuation
from ingest import FTS_TABLE_SQL, RE_PUMMYEONG, _SCHEMA_VERSION, _fingerprint, norm_title, select_renditions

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


def digest(path: Path) -> tuple[int, str]:
    h = hashlib.sha256()
    size = 0
    with path.open("rb") as source:
        for block in iter(lambda: source.read(1024 * 1024), b""):
            size += len(block)
            h.update(block)
    return size, h.hexdigest()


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
        for line in entry["body"].split("\n"):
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


def validate_mfds_items(items_dir: Path = MFDS_ITEMS) -> list[str]:
    errors: list[str] = []
    for path in sorted(items_dir.glob("*.json")) if items_dir.exists() else []:
        try:
            item = json.loads(path.read_text(encoding="utf-8"))
            sequence = str(item["item_seq"])
            if item.get("schema_version") != 1 or item.get("complete") is not True:
                raise ValueError("schema-v1 MFDS 품목 형식에 맞지 않습니다")
            if not re.fullmatch(r"[0-9]+", sequence) or path.stem != sequence:
                raise ValueError("파일명과 품목기준코드가 다릅니다")
            for field in ("item_name", "entp_name", "main_item_ingr", "permit_date"):
                if not isinstance(item[field], str):
                    raise ValueError(f"필수 품목 정보의 형식이 잘못되었습니다: {field}")
            if not isinstance(item.get("main_item_ingr_eng", ""), str):
                raise ValueError("품목 정보의 형식이 잘못되었습니다: main_item_ingr_eng")
            if has_credential_query(item["source_url"]):
                raise ValueError("출처 URL에 인증정보가 들어 있습니다")
            revisions = item["revisions"]
            if not isinstance(revisions, list) or not revisions:
                raise ValueError("효능·효과 관찰 이력이 없습니다")
            seen: set[str] = set()
            for revision in revisions:
                text = revision["ee_text"]
                content_hash = revision["content_sha256"]
                if hashlib.sha256(text.encode("utf-8")).hexdigest() != content_hash:
                    raise ValueError("효능·효과 SHA-256이 일치하지 않습니다")
                if revision["revision_id"] != f"{sequence}-{content_hash[:8]}":
                    raise ValueError("허가사항 개정 식별자가 일치하지 않습니다")
                if content_hash in seen:
                    raise ValueError("같은 효능·효과 개정이 중복되었습니다")
                seen.add(content_hash)
                try:
                    first = datetime.fromisoformat(revision["first_observed_at"])
                    last = datetime.fromisoformat(revision["last_observed_at"])
                except (TypeError, ValueError):
                    raise ValueError("관찰 시각이 ISO 8601 형식에 맞지 않습니다") from None
                if first.tzinfo is None or last.tzinfo is None or first > last:
                    raise ValueError("관찰 시각의 시간대 또는 순서가 올바르지 않습니다")
        except (OSError, KeyError, TypeError, ValueError, json.JSONDecodeError) as exc:
            errors.append(f"{path}: {exc}")
    return errors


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


def _normalized_provenance(document: dict, meta: dict) -> None:
    if (document.get("schema_version") != _SCHEMA_VERSION or document.get("parser_version") != PARSER_VERSION
            or document.get("input_fingerprint") != _fingerprint(meta)):
        raise ValueError("정규화 문서의 출처 스키마, 파서 버전 또는 입력 지문이 일치하지 않습니다")
    source = {attachment["ordinal"]: attachment for attachment in meta["attachments"]}
    parsed = {attachment["ordinal"]: attachment for attachment in document["attachments"]}
    if len(parsed) != len(document["attachments"]) or any(type(ordinal) is not int for ordinal in parsed):
        raise ValueError("정규화 첨부파일 순번이 중복되었거나 잘못되었습니다")
    if set(source) != set(parsed):
        raise ValueError("첨부파일 출처 집합이 일치하지 않습니다")
    selected_ordinals = {attachment["ordinal"] for attachment in select_renditions(meta["attachments"])}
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
    for entry in document["entries"]:
        ordinal = entry["attachment_ordinal"]
        if type(ordinal) is not int:
            raise ValueError("항목의 첨부파일 순번은 정수여야 합니다")
        attachment = parsed.get(ordinal)
        if (attachment is None or attachment["sha256"] != entry["attachment_sha256"]
                or attachment["parser_status"] != "complete"):
            raise ValueError("항목의 출처 정보가 일치하지 않습니다")


def validate() -> list[str]:
    errors: list[str] = []
    metas: dict[str, dict] = {}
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
        except (OSError, KeyError, TypeError, ValueError, json.JSONDecodeError) as exc:
            errors.append(f"{meta_path}: {exc}")

    errors.extend(_notice_list_errors(metas))
    normalized: dict[str, dict] = {}
    for path in sorted(NORMALIZED.glob("*.json")) if NORMALIZED.exists() else []:
        try:
            document = json.loads(path.read_text(encoding="utf-8"))
            validate_notice_dates(document["version"])
            sequence = document["version"]["행정규칙일련번호"]
            if sequence in normalized:
                raise ValueError(f"정규화 일련번호가 중복되었습니다: {sequence}")
            if document.get("complete") is not True or sequence not in metas:
                raise ValueError("원본이 없거나 내용이 온전하지 않은 정규화 문서입니다")
            if document["version"] != metas[sequence]["version"]:
                raise ValueError("정규화 문서의 고시 정보가 원본 매니페스트와 다릅니다")
            _normalized_provenance(document, metas[sequence])
            boundary_errors = entry_boundary_errors(document)
            if boundary_errors:
                raise ValueError("; ".join(boundary_errors))
            normalized[sequence] = document
        except (OSError, KeyError, TypeError, ValueError, json.JSONDecodeError) as exc:
            errors.append(f"{path}: {exc}")
    if set(metas) != set(normalized):
        missing = sorted(set(metas) - set(normalized))
        extra = sorted(set(normalized) - set(metas))
        errors.append(f"정규화 문서 범위가 일치하지 않습니다: 누락={missing} 추가={extra}")

    errors.extend(revision_title_errors(normalized.values()))
    errors.extend(validate_mfds_items())

    errors.extend(validate_database(normalized))
    errors.extend(validate_hira_baselines(normalized.values()))
    return errors


def validate_hira_baselines(documents, data: Path | None = None, *, required: bool = False) -> list[str]:
    data = DATA if data is None else data
    try:
        from hira_drug_site import select_baselines

        select_baselines(documents, data, required=required)
    except (ImportError, OSError, KeyError, TypeError, ValueError) as exc:
        return [f"HIRA 단독 기준 검증 실패: {exc}"]
    return []


def validate_database(normalized: dict[str, dict]) -> list[str]:
    if not DB_PATH.is_file():
        return [f"데이터베이스가 없습니다: {DB_PATH}"]
    expected_versions = {sequence: document["version"] for sequence, document in normalized.items()}
    expected_entries = sum(len(document["entries"]) for document in normalized.values())
    entry_fields = ("body", "action", "title")
    expected_rows = {
        (sequence, entry["attachment_ordinal"], entry["block_identity"]): tuple(entry[field] for field in entry_fields)
        for sequence, document in normalized.items()
        for entry in document["entries"]
    }
    errors: list[str] = []
    if len(expected_rows) != expected_entries:
        errors.append("정규화 항목 식별자(일련번호, 첨부 순번, block_identity)가 중복됩니다")
    # FTS5 integrity-check is an INSERT and needs a writable connection; check a temporary copy, never the original.
    try:
        with tempfile.TemporaryDirectory(prefix="verify-db-") as scratch:
            copy = Path(scratch) / DB_PATH.name
            shutil.copyfile(DB_PATH, copy)
            errors.extend(_check_database_copy(copy, expected_versions, expected_rows, entry_fields))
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
    path: Path, expected_versions: dict[str, dict], expected_rows: dict[tuple[str, int, str], tuple[str, ...]],
    entry_fields: tuple[str, ...],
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
            "SELECT v.일련번호, a.ordinal, e.block_identity, e.body, e.action, e.title FROM entries e "
            "JOIN versions v ON v.ver_id = e.ver_id "
            "JOIN attachments a ON a.attachment_id = e.attachment_id AND a.ver_id = e.ver_id"
        ).fetchall()
        stored_rows = {(sequence, ordinal, identity): (body, action, title)
                       for sequence, ordinal, identity, body, action, title in rows}
        if (entry_count != len(expected_rows) or len(rows) != len(stored_rows)
                or stored_rows.keys() != expected_rows.keys()):
            missing = sorted(expected_rows.keys() - stored_rows.keys())[:3]
            extra = sorted(stored_rows.keys() - expected_rows.keys())[:3]
            errors.append(
                f"SQLite 항목 {entry_count}개가 정규화 항목 {len(expected_rows)}개와 일치하지 않습니다"
                f" (누락 예={missing} 추가 예={extra})"
            )
        for key in sorted(stored_rows.keys() & expected_rows.keys()):
            different_fields = [field for field, actual, expected in zip(entry_fields, stored_rows[key], expected_rows[key])
                                if actual != expected]
            if different_fields:
                errors.append(f"SQLite 항목의 내용이 정규화 문서와 다릅니다: {key} ({', '.join(different_fields)})")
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
    errors = validate()
    if errors:
        for error in errors:
            print(f"[오류] {error}", file=sys.stderr)
        raise SystemExit(f"검증에서 오류 {len(errors)}건이 발생했습니다")
    print("검증을 통과했습니다")


if __name__ == "__main__":
    main()
