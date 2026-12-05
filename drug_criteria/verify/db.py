from __future__ import annotations

import re
import shutil
import sqlite3
import tempfile
from pathlib import Path

from drug_criteria.contracts.criteria_constants import FTS_TABLE_SQL


def validate_database(normalized: dict[str, dict], db_path: Path) -> list[str]:
    if not db_path.is_file():
        return [f"데이터베이스가 없습니다: {db_path}"]
    expected_versions = {sequence: document["version"] for sequence, document in normalized.items()}
    expected_entries = sum(len(document["entries"]) for document in normalized.values())
    expected_rows = {
        (sequence, entry["attachment_ordinal"], entry["block_identity"], entry["action"], entry.get("row_ordinal", 1)):
        (entry["body"], entry["title"])
        for sequence, document in normalized.items()
        for entry in document["entries"]
    }
    expected_sources = {
        (sequence, item["ordinal"]): (item["source_url"], item["qa_source"]["source_page"],
                                     item["qa_source"]["source_ordinal"], item["qa_source"]["attribution"])
        for sequence, document in normalized.items()
        for item in document.get("attachments", ()) if "qa_source" in item
    }
    errors: list[str] = []
    if len(expected_rows) != expected_entries:
        errors.append("정규화 항목 식별자(일련번호, 첨부 순번, block_identity, 조치, 행 순번)가 중복됩니다")
    try:
        with tempfile.TemporaryDirectory(prefix="verify-db-") as scratch:
            copy = Path(scratch) / db_path.name
            shutil.copyfile(db_path, copy)
            errors.extend(_check_database_copy(copy, expected_versions, expected_rows, expected_sources))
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
    expected_sources: dict[tuple[str, int], tuple[str, str, int, str]],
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
        has_sources = con.execute("SELECT 1 FROM sqlite_schema WHERE type = 'table' AND name = 'qa_sources'").fetchone()
        sources = con.execute("""
            SELECT v.일련번호, a.ordinal, a.source_url, q.source_page, q.source_ordinal, q.attribution
            FROM qa_sources q JOIN attachments a ON a.attachment_id = q.attachment_id
            JOIN versions v ON v.ver_id = a.ver_id
        """) if has_sources else ()
        if {(sequence, ordinal): tuple(fields) for sequence, ordinal, *fields in sources} != expected_sources:
            errors.append("SQLite 보충 첨부의 출처와 이용 조건이 정규화 문서와 일치하지 않습니다")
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
