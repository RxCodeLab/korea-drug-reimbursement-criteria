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

from common import DATA, DATE_YYYYMMDD, DB_PATH, RAW, has_credential_query, validate_credential_fields
from fetch_mfds import CAUTIONS_PATH, EE, SCHEMA_VERSION, UD, DocSpec
from documents import normalize_punctuation
from ingest import RE_PUMMYEONG, norm_title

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


MFDS_PRODUCT_COLUMNS = (
    "item_seq", "item_name", "entp_name", "permit_date", "cancel_date", "status", "main_item_ingr",
    "main_item_ingr_eng", "edi_code", "atc_code", "source_url",
)


def _validate_mfds_date(value: str, *, legacy: bool = False) -> None:
    if legacy and re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
        value = value.replace("-", "")
    if not DATE_YYYYMMDD.fullmatch(value):
        raise ValueError("날짜는 YYYYMMDD 형식이어야 합니다")
    datetime.strptime(value, "%Y%m%d")


def _validate_mfds_timestamp(value: object) -> None:
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z", value):
        raise ValueError("관찰 시각은 UTC ISO 형식이어야 합니다")
    datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ")


def _validate_mfds_source(record: dict) -> None:
    if "source_url" in record:
        source = record["source_url"]
        if not isinstance(source, str) or not source.startswith("https://") or has_credential_query(source):
            raise ValueError("출처 URL 형식이 잘못되었거나 인증정보가 들어 있습니다")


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
        for field in ("first_observed_at", "last_observed_at"):
            _validate_mfds_timestamp(revision[field])
        if "official_revision_date" in revision:
            _validate_mfds_date(revision["official_revision_date"], legacy=spec is EE)
        _validate_mfds_source(revision)


def read_mfds_item(path: Path) -> dict:
    item = json.loads(path.read_text(encoding="utf-8"))
    if (not isinstance(item, dict) or type(item.get("schema_version")) is not int
            or item["schema_version"] != SCHEMA_VERSION or item.get("complete") is not True):
        raise ValueError("식약처 품목 스키마가 일치하지 않습니다")
    if any(not isinstance(item.get(column), str) for column in MFDS_PRODUCT_COLUMNS):
        raise ValueError("식약처 품목 필드가 없거나 형식이 잘못되었습니다")
    if item["item_seq"] != path.stem:
        raise ValueError("파일명과 품목기준코드가 다릅니다")
    _validate_mfds_source(item)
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
                _validate_mfds_source(caution)
                seen.add(sequence)
            except (TypeError, ValueError) as exc:
                raise ValueError(f"{path}:{number}: {exc}") from None
            yield caution
    if not seen:
        raise ValueError(f"{path}: 주의사항 목록이 비어 있습니다")


def validate() -> list[str]:
    errors: list[str] = []
    metas: dict[str, dict] = {}
    for meta_path in sorted(RAW.glob("*/meta.json")):
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
            if meta.get("schema_version") != 1 or meta.get("complete") is not True:
                raise ValueError("schema-v1 매니페스트 형식에 맞지 않습니다")
            version = meta["version"]
            sequence = version["행정규칙일련번호"]
            if sequence in metas:
                raise ValueError(f"일련번호가 중복되었습니다: {sequence}")
            attachments = meta["attachments"]
            if not attachments:
                raise ValueError("첨부파일이 없습니다")
            ordinals: set[int] = set()
            for attachment in attachments:
                ordinal = attachment["ordinal"]
                if ordinal in ordinals:
                    raise ValueError(f"첨부파일 순번이 중복되었습니다: {ordinal}")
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

    normalized: dict[str, dict] = {}
    for path in sorted(NORMALIZED.glob("*.json")) if NORMALIZED.exists() else []:
        try:
            document = json.loads(path.read_text(encoding="utf-8"))
            sequence = document["version"]["행정규칙일련번호"]
            if document.get("complete") is not True or sequence not in metas:
                raise ValueError("원본이 없거나 내용이 온전하지 않은 정규화 문서입니다")
            if document["version"] != metas[sequence]["version"]:
                raise ValueError("정규화 문서의 고시 정보가 원본 매니페스트와 다릅니다")
            source = {a["ordinal"]: a["sha256"] for a in metas[sequence]["attachments"]}
            parsed = {a["ordinal"]: a for a in document["attachments"]}
            if set(source) != set(parsed):
                raise ValueError("첨부파일 출처 집합이 일치하지 않습니다")
            if any(parsed[o]["sha256"] != sha for o, sha in source.items()):
                raise ValueError("첨부파일 출처 SHA-256이 일치하지 않습니다")
            for entry in document["entries"]:
                if source.get(entry["attachment_ordinal"]) != entry["attachment_sha256"]:
                    raise ValueError("항목의 출처 정보가 일치하지 않습니다")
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
    if CAUTIONS_PATH.exists():
        try:
            for _ in read_mfds_cautions(CAUTIONS_PATH):
                pass
        except (OSError, ValueError) as exc:
            errors.append(str(exc))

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
    expected_entries = sum(len(document["entries"]) for document in normalized.values())
    expected_keys = {
        (sequence, entry["attachment_ordinal"], entry["block_identity"])
        for sequence, document in normalized.items()
        for entry in document["entries"]
    }
    errors: list[str] = []
    if len(expected_keys) != expected_entries:
        errors.append("정규화 항목 식별자(일련번호, 첨부 순번, block_identity)가 중복됩니다")
    # FTS5 integrity-check is an INSERT and needs a writable connection; check a temporary copy, never the original.
    try:
        with tempfile.TemporaryDirectory(prefix="verify-db-") as scratch:
            copy = Path(scratch) / DB_PATH.name
            shutil.copyfile(DB_PATH, copy)
            errors.extend(_check_database_copy(copy, normalized, expected_entries, expected_keys))
    except (OSError, sqlite3.Error) as exc:
        errors.append(f"SQLite 검증 실패: {exc}")
    return errors


def _check_database_copy(
    path: Path, normalized: dict[str, dict], expected_entries: int, expected_keys: set[tuple[str, int, str]],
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
        versions = con.execute("SELECT count(*) FROM versions").fetchone()[0]
        if versions != len(normalized):
            errors.append(f"SQLite 버전 수 {versions}개가 정규화 문서 수 {len(normalized)}개와 다릅니다")
        stored_keys = set(con.execute(
            "SELECT v.일련번호, a.ordinal, e.block_identity FROM entries e "
            "JOIN versions v ON v.ver_id = e.ver_id JOIN attachments a ON a.attachment_id = e.attachment_id"
        ).fetchall())
        if len(stored_keys) != expected_entries or stored_keys != expected_keys:
            missing = sorted(expected_keys - stored_keys)[:3]
            extra = sorted(stored_keys - expected_keys)[:3]
            errors.append(
                f"SQLite 항목 {len(stored_keys)}개가 정규화 항목 {expected_entries}개와 일치하지 않습니다"
                f" (누락 예={missing} 추가 예={extra})"
            )
        # count(*) on an external-content FTS reads the source table, so check the index itself (raises on failure).
        con.execute("INSERT INTO fts(fts) VALUES('integrity-check')")
        for sequence, document in normalized.items():
            for entry in document["entries"][:1]:
                matched = con.execute(
                    "SELECT count(*) FROM fts f JOIN entries e ON e.id = f.rowid JOIN versions v ON v.ver_id = e.ver_id "
                    "WHERE v.일련번호 = ? AND e.block_identity = ? AND fts MATCH ?",
                    (sequence, entry["block_identity"], _fts_phrase(entry["title"])),
                ).fetchone()[0]
                if matched != 1:
                    errors.append(f"FTS 색인이 항목 제목을 찾지 못합니다: {sequence} {entry['title'][:40]}")
                    break
    finally:
        con.close()
    return errors


def _fts_phrase(text: str) -> str:
    """The title's first word as a quoted FTS5 phrase token."""
    words = [w for w in re.split(r"[^0-9A-Za-z가-힣]+", text) if w]
    return '"' + (words[0] if words else text).replace('"', '""') + '"'


def main() -> None:
    errors = validate()
    if errors:
        for error in errors:
            print(f"[오류] {error}", file=sys.stderr)
        raise SystemExit(f"검증에서 오류 {len(errors)}건이 발생했습니다")
    print("검증을 통과했습니다")


if __name__ == "__main__":
    main()
