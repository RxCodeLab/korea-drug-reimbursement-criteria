from __future__ import annotations

import fcntl
import json
import os
import sqlite3
import tempfile
from collections import defaultdict, deque
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from drug_criteria.infra.common import (
    DATA, DB_PATH, RAW, atomic_json, file_sha256, has_credential_query,
    supported_attachment_type, validate_credential_urls, validate_notice_dates,
)
from drug_criteria.parsing.criteria_annex import _existing_annex_text, parse_annex_entries, split_annex, split_blocks
from drug_criteria.contracts.criteria_constants import CRITERIA_SCHEMA_VERSION as _SCHEMA_VERSION
from drug_criteria.contracts.criteria_constants import FTS_TABLE_SQL, MAX_BODY_CHARS, RE_ANNEX_START, RE_PUMMYEONG, norm_title
from drug_criteria.contracts.criterion_text import criterion_text, criterion_wraps
from drug_criteria.storage.normalized import NORMALIZED
from drug_criteria.storage.fingerprints import normalized_set_sha256
from drug_criteria.ingest.paragraphs import with_source_paragraphs
from drug_criteria.sources.law.renditions import _attachment_path, _canonical, _fingerprint, select_renditions
from drug_criteria.parsing.documents import PARSER_VERSION, ExtractionError, RhwpVersionError, extract_document, reviewed_qa_body
from drug_criteria.parsing.shared_qa import attachment_records
from drug_criteria.storage.qa_sources import load_qa_reviews, standalone_qa_metadata, with_qa_attachments
from drug_criteria.storage.shared_qa import load_records
from drug_criteria.contracts.text_normalization import normalize_punctuation

_REQUIRED_ROLES = {"annex", "notice"}


def _validate_meta(path: Path) -> dict[str, Any]:
    try:
        meta = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise RuntimeError(f"메타데이터가 잘못되었습니다: {path}") from exc
    if meta.get("schema_version") != _SCHEMA_VERSION or meta.get("complete") is not True:
        raise RuntimeError(f"메타데이터가 불완전하거나 지원하지 않는 형식입니다: {path}")
    version = meta.get("version")
    attachments = meta.get("attachments")
    required_version = {"행정규칙일련번호", "시행일자", "발령일자", "발령번호", "행정규칙명"}
    if isinstance(version, dict) and "행정규칙일련번호" in version and not isinstance(version["행정규칙일련번호"], str):
        raise RuntimeError(f"고시 일련번호는 문자열이어야 합니다: {path}")
    if not isinstance(version, dict) or not required_version <= version.keys() or not isinstance(attachments, list):
        raise RuntimeError(f"메타데이터가 표준 구조에 맞지 않습니다: {path}")
    try:
        validate_notice_dates(version)
    except ValueError as exc:
        raise RuntimeError(f"{path}: {exc}") from exc
    seen_ordinals: set[int] = set()
    for attachment in attachments:
        required = {"ordinal", "source_url", "original_name", "stored_name", "format", "role", "size", "sha256", "status"}
        if not isinstance(attachment, dict) or not required <= attachment.keys():
            raise RuntimeError(f"첨부파일 정보가 표준 구조에 맞지 않습니다: {path}")
        if attachment["status"] != "complete" or not supported_attachment_type(attachment):
            raise RuntimeError(f"지원하지 않거나 내용이 온전하지 않은 첨부파일입니다: {path}")
        if type(attachment["ordinal"]) is not int or attachment["ordinal"] in seen_ordinals:
            raise RuntimeError(f"첨부파일 순번이 중복되었거나 잘못되었습니다: {path}")
        if has_credential_query(str(attachment["source_url"])):
            raise RuntimeError(f"인증정보가 포함된 원본 URL은 허용되지 않습니다: {path}")
        seen_ordinals.add(attachment["ordinal"])
    return meta


def _prepare_version(version_dir: Path, meta: dict[str, Any], qa_records=None) -> tuple[dict[str, Any], bool]:
    if qa_records is None:
        qa_records = load_records()
    notice = meta["version"].get("발령번호")
    confirmed = {item["ordinal"]: matches for item in meta["attachments"]
                 if (matches := attachment_records(qa_records, notice, item))}
    fingerprint = _fingerprint(meta)
    output_path = NORMALIZED / f"{meta['version']['행정규칙일련번호']}.json"
    cached_attachments: dict[int, dict] = {}
    selected = None
    cached_entries: dict[int, list[dict]] = defaultdict(list)
    if not confirmed and output_path.exists():
        try:
            existing = json.loads(output_path.read_text(encoding="utf-8"))
            if (existing.get("complete") is True and existing.get("schema_version") == _SCHEMA_VERSION
                    and existing.get("input_fingerprint") == fingerprint
                    and existing.get("parser_version") == PARSER_VERSION
                    and isinstance(existing.get("attachments"), list)
                    and isinstance(existing.get("entries"), list)
                    and not any("shared_qa" in entry for entry in existing["entries"])):
                if all(item.get("parser_status") in ("complete", "not_selected") for item in existing["attachments"]):
                    return existing, False
                cached_attachments = {item["ordinal"]: item for item in existing["attachments"]
                                      if item.get("parser_status") == "complete"}
                for entry in existing["entries"]:
                    cached_entries[entry["attachment_ordinal"]].append(entry)
                selected = {item["ordinal"] for item in existing["attachments"] if item["selected"]}
        except (OSError, json.JSONDecodeError, AttributeError, KeyError, TypeError):
            cached_attachments.clear()
            cached_entries.clear()

    if selected is None:
        selected = {item["ordinal"] for item in select_renditions(meta["attachments"], version_dir)}
    output_attachments: list[dict[str, Any]] = []
    entries: list[dict[str, Any]] = []
    for attachment in sorted(meta["attachments"], key=lambda item: item["ordinal"]):
        record = dict(attachment)
        record.update({"parser_version": PARSER_VERSION, "selected": attachment["ordinal"] in selected,
                       "parser_status": "not_selected"})
        if attachment["ordinal"] not in selected:
            output_attachments.append(record)
            continue
        try:
            path = _attachment_path(version_dir, attachment)
            previous = cached_attachments.get(attachment["ordinal"])
            if (previous and previous.get("sha256") == attachment["sha256"]
                    and previous.get("parser_version") == PARSER_VERSION
                    and all(entry.get("attachment_sha256") == attachment["sha256"]
                            for entry in cached_entries[attachment["ordinal"]])):
                output_attachments.append(previous)
                entries.extend(cached_entries[attachment["ordinal"]])
                continue
            qa_body = None
            if "qa_source" in attachment:
                qa_body = reviewed_qa_body(path, attachment, extract=extract_document)
                text = qa_body["body"]
                validate_credential_urls(qa_body.get("source_body", text))
                if qa_body.get("tables"):
                    record["table_count"] = len(qa_body["tables"])
            else:
                text = extract_document(path, attachment["format"], annex=attachment["role"] == "annex")
            if not text.strip():
                raise ExtractionError("문서에서 텍스트를 추출하지 못했습니다")
            record["parser_status"] = "complete"
            if attachment["role"] == "annex":
                annex, details, _, _ = parse_annex_entries(text, attachment, confirmed.get(attachment["ordinal"], ()))
                record.update(details)
                entries.extend(annex)
            else:
                identity = f"__{attachment['role']}__{attachment['sha256']}"
                entries.append({"action": attachment["role"], "class_no": "", "class_header": "",
                                "title": attachment["original_name"], **(qa_body or {"body": str(text)}),
                                "attachment_ordinal": attachment["ordinal"], "attachment_sha256": attachment["sha256"],
                                "block_identity": identity})
                if getattr(text, "line_cells", None) is not None:
                    record["cell_tables"] = text.cell_tables
                    entries[-1]["line_cells"] = text.line_cells
        except RhwpVersionError:
            raise
        except (ExtractionError, RuntimeError) as exc:
            record["parser_status"] = "failed"
            record["parser_error"] = str(exc)
            if attachment["role"] in _REQUIRED_ROLES or "qa_source" in attachment:
                raise RuntimeError(f"필수 {attachment['role']} 파일을 파싱하지 못했습니다: {version_dir.name}/{attachment['stored_name']}: {exc}") from exc
        output_attachments.append(record)
    normalized = {"schema_version": _SCHEMA_VERSION, "complete": True, "input_fingerprint": fingerprint,
                  "parser_version": PARSER_VERSION, "version": meta["version"],
                  "attachments": output_attachments, "entries": entries}
    return normalized, True


def _write_version(normalized: dict[str, Any]) -> None:
    output_path = NORMALIZED / f"{normalized['version']['행정규칙일련번호']}.json"
    NORMALIZED.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile("wb", dir=NORMALIZED, prefix=".normalized-",
                                     suffix=".tmp", delete=False) as tmp:
        tmp.write(_canonical(normalized) + b"\n")
        temp_name = tmp.name
    os.replace(temp_name, output_path)


def _parse_version(version_dir: Path, meta: dict[str, Any], qa_records=None) -> dict[str, Any]:
    normalized, needs_write = _prepare_version(version_dir, meta, qa_records)
    if needs_write:
        _write_version(normalized)
    return normalized


def _rebuild_database(documents: list[dict[str, Any]]) -> tuple[int, int]:
    tmp = DB_PATH.with_name(DB_PATH.name + ".tmp")
    if tmp.exists():
        tmp.unlink()
    con = sqlite3.connect(tmp)
    try:
        con.execute("PRAGMA foreign_keys = ON")
        con.executescript("""
        CREATE TABLE versions(
          ver_id INTEGER PRIMARY KEY, 효력일 TEXT NOT NULL CHECK(length(효력일) = 8),
          발령번호 TEXT NOT NULL, 발령일자 TEXT NOT NULL, 일련번호 TEXT NOT NULL UNIQUE,
          행정규칙명 TEXT NOT NULL);
        CREATE TABLE attachments(
          attachment_id INTEGER PRIMARY KEY, ver_id INTEGER NOT NULL REFERENCES versions(ver_id),
          ordinal INTEGER NOT NULL, source_url TEXT NOT NULL CHECK(instr(lower(source_url), 'law_oc') = 0),
          original_name TEXT NOT NULL, stored_name TEXT NOT NULL, format TEXT NOT NULL CHECK(format IN ('hwpx','hwp','pdf')),
          role TEXT NOT NULL CHECK(role IN ('annex','notice','qa','transition','reason','comparison','other')),
          size INTEGER NOT NULL CHECK(size >= 0), sha256 TEXT NOT NULL CHECK(length(sha256) = 64),
          parser_version TEXT NOT NULL, parser_status TEXT NOT NULL CHECK(parser_status IN ('complete','failed','not_selected')),
          UNIQUE(ver_id, ordinal));
        CREATE TABLE qa_sources(
          attachment_id INTEGER PRIMARY KEY REFERENCES attachments(attachment_id),
          source_page TEXT NOT NULL, source_ordinal INTEGER NOT NULL, attribution TEXT NOT NULL);
        CREATE TABLE entries(
          id INTEGER PRIMARY KEY, ver_id INTEGER NOT NULL REFERENCES versions(ver_id),
          attachment_id INTEGER NOT NULL REFERENCES attachments(attachment_id), action TEXT NOT NULL,
          class_no TEXT NOT NULL, class_header TEXT NOT NULL, title TEXT NOT NULL CHECK(length(title) > 0),
          norm_key TEXT NOT NULL, body TEXT NOT NULL, block_identity TEXT NOT NULL,
          search_body TEXT,
          criterion_wraps TEXT NOT NULL DEFAULT '[]',
          row_ordinal INTEGER NOT NULL DEFAULT 1 CHECK(row_ordinal >= 1),
          UNIQUE(ver_id, attachment_id, block_identity, action, row_ordinal));
        """)
        con.execute(f"""
            CREATE VIEW search_entries AS
            SELECT id, title, CASE WHEN class_no = '' THEN coalesce(search_body, body)
                ELSE substr(coalesce(search_body, body), 1, {MAX_BODY_CHARS}) END AS body FROM entries
        """)
        con.execute(FTS_TABLE_SQL)
        versions = entries = 0
        for document in sorted(documents, key=lambda item: item["version"]["행정규칙일련번호"]):
            version = document["version"]
            cur = con.execute("INSERT INTO versions(효력일,발령번호,발령일자,일련번호,행정규칙명) VALUES(?,?,?,?,?)",
                              (version["시행일자"], version["발령번호"], version["발령일자"],
                               version["행정규칙일련번호"], version["행정규칙명"]))
            ver_id = cur.lastrowid
            versions += 1
            attachment_ids: dict[int, int] = {}
            attachments = {attachment["ordinal"]: attachment
                           for attachment in with_source_paragraphs(document, RAW)["attachments"]}
            for attachment in document["attachments"]:
                cur = con.execute("INSERT INTO attachments(ver_id,ordinal,source_url,original_name,stored_name,format,role,size,sha256,parser_version,parser_status) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                                  (ver_id, attachment["ordinal"], attachment["source_url"], attachment["original_name"], attachment["stored_name"], attachment["format"], attachment["role"], attachment["size"], attachment["sha256"], attachment["parser_version"], attachment["parser_status"]))
                attachment_ids[attachment["ordinal"]] = cur.lastrowid
                if "qa_source" in attachment:
                    source = attachment["qa_source"]
                    con.execute("INSERT INTO qa_sources VALUES(?,?,?,?)",
                                (cur.lastrowid, source["source_page"], source["source_ordinal"], source["attribution"]))
            for entry in document["entries"]:
                ordinal = entry["attachment_ordinal"]
                wraps = criterion_wraps(entry, attachments[ordinal])
                rendered = criterion_text(entry, attachments[ordinal], wraps=wraps)
                search_body = rendered.get("source_body", rendered["body"])
                con.execute("INSERT INTO entries(ver_id,attachment_id,action,class_no,class_header,title,norm_key,body,block_identity,row_ordinal,search_body,criterion_wraps) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                            (ver_id, attachment_ids[ordinal], entry["action"], entry["class_no"], entry["class_header"], entry["title"], norm_title(entry["class_no"], entry["title"]), entry["body"], entry["block_identity"], entry.get("row_ordinal", 1), search_body, json.dumps(list(wraps.items()))))
                entries += 1
        con.execute("INSERT INTO fts(fts) VALUES('rebuild')")
        con.commit()
    finally:
        con.close()
    os.replace(tmp, DB_PATH)
    return versions, entries


def _notice_metadata() -> tuple[list[tuple[Path, dict[str, Any]]], Exception | None]:
    notices = []
    reviews = load_qa_reviews(DATA)
    for version_dir in sorted(RAW.iterdir()):
        meta_path = version_dir / "meta.json"
        try:
            if version_dir.is_dir() and meta_path.is_file():
                notices.append((version_dir, with_qa_attachments(_validate_meta(meta_path), reviews)))
        except Exception as exc:
            return notices, exc
    for folder, meta in standalone_qa_metadata(RAW, reviews).values():
        if any(meta["version"]["행정규칙일련번호"] == original["version"]["행정규칙일련번호"]
               for _, original in notices):
            return notices, ValueError("독립 질의응답의 고시 식별자가 중복되었습니다")
        notices.append((folder, with_qa_attachments(meta, reviews)))
    if reviews.keys() - {meta["version"]["행정규칙일련번호"] for _, meta in notices}:
        return notices, ValueError("이용 검토 기록의 연결 고시가 없습니다")
    return notices, None


def parse_notices(workers: int = 4) -> list[dict[str, Any]]:
    qa_records = load_records()
    notices, metadata_error = _notice_metadata()
    if workers == 1:
        documents = [_parse_version(version_dir, meta, qa_records) for version_dir, meta in notices]
        if metadata_error is not None:
            raise metadata_error
        return documents

    documents = []
    seen_sequences = set()
    pending = deque()

    def consume_next() -> None:
        normalized, needs_write = pending.popleft().result()
        if needs_write:
            _write_version(normalized)
        documents.append(normalized)

    with ThreadPoolExecutor(max_workers=workers) as pool:
        for version_dir, meta in notices:
            sequence = meta["version"]["행정규칙일련번호"]
            if sequence in seen_sequences:
                while pending:
                    consume_next()
                documents.append(_parse_version(version_dir, meta, qa_records))
            else:
                seen_sequences.add(sequence)
                pending.append(pool.submit(_prepare_version, version_dir, meta, qa_records))
                if len(pending) == workers:
                    consume_next()
        while pending:
            consume_next()
    if metadata_error is not None:
        raise metadata_error
    return documents


def ingest(*, prepare_hira) -> None:
    parent_fd = os.open(DATA.parent, os.O_RDONLY)
    try:
        fcntl.flock(parent_fd, fcntl.LOCK_EX)
        run = DB_PATH.with_name("ingest-run.json")
        run.unlink(missing_ok=True)

        documents = parse_notices()
        prepare_hira(documents, DATA)
        versions, entries = _rebuild_database(documents)
        files = (NORMALIZED / f"{document['version']['행정규칙일련번호']}.json" for document in documents)
        snapshot = {
            "db_sha256": file_sha256(DB_PATH),
            "normalized_sha256": normalized_set_sha256(NORMALIZED, files),
        }
        print(f"버전={versions}개 항목={entries}개 → {DB_PATH}")
        atomic_json(run, snapshot)
    finally:
        os.close(parent_fd)
