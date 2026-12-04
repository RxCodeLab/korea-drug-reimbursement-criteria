from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from collections import Counter
from contextlib import closing
from pathlib import Path
from typing import Any
from urllib.parse import quote
from zipfile import BadZipFile, ZipFile

from drug_criteria.infra.common import DATA, LAW_ATTACHMENT_FORMAT_RANK, file_sha256
from drug_criteria.contracts.criterion_text import needs_source_paragraphs, paragraph_evidence


NORMALIZED = DATA / "normalized"


class SourceParagraphError(RuntimeError):
    pass


class IngestedWrapsError(RuntimeError):
    def __init__(self):
        super().__init__("검색 DB의 줄바꿈 판정을 확인할 수 없습니다. `python ingest.py`를 실행한 뒤 다시 시도하세요.")


def database_snapshot(database: Path) -> str | None:
    try:
        return file_sha256(database)
    except OSError:
        return None


def with_ingested_wraps(documents: list[dict], database: Path) -> list[dict]:
    import sqlite3

    try:
        with closing(sqlite3.connect(f"{database.resolve().as_uri()}?mode=ro", uri=True)) as con:
            columns = {column[1] for column in con.execute("PRAGMA table_info(entries)")}
            if "criterion_wraps" not in columns:
                raise IngestedWrapsError()
            rows = con.execute("""
                SELECT v.일련번호, a.ordinal, e.block_identity, e.action, e.row_ordinal, e.criterion_wraps
                FROM entries e JOIN versions v USING (ver_id) JOIN attachments a USING (attachment_id)
            """)
            wraps = {tuple(key): dict(json.loads(value)) for *key, value in rows}
        return [
            {**document, "entries": [
                {**entry, "criterion_wraps": wraps[
                    document["version"]["행정규칙일련번호"], entry["attachment_ordinal"],
                    entry["block_identity"], entry["action"], entry.get("row_ordinal", 1)
                ]}
                for entry in document["entries"]
            ]}
            for document in documents
        ]
    except (sqlite3.Error, KeyError, TypeError, ValueError) as error:
        raise IngestedWrapsError() from error


def load_normalized(normalized: Path = NORMALIZED) -> list[dict]:
    if not normalized.is_dir():
        return []
    documents = []
    for path in sorted(normalized.glob("*.json")):
        document = json.loads(path.read_text(encoding="utf-8"))
        if document.get("complete") is not True:
            raise RuntimeError(f"incomplete normalized document: {path}")
        documents.append(document)
    return documents


def _canonical(value: Any) -> bytes:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")


def _fingerprint(meta: dict[str, Any]) -> str:
    return hashlib.sha256(_canonical({"version": meta["version"], "attachments": meta["attachments"]})).hexdigest()


def _normalized_stem(name: str) -> str:
    stem = unicodedata.normalize("NFKC", Path(name).stem).casefold()
    return re.sub(r"[^0-9a-z가-힣]+", "", stem)


def _rendition_content(path: Path, attachment: dict[str, Any]) -> str:
    if attachment["format"] != "hwpx":
        return attachment["sha256"]
    try:
        with ZipFile(path) as archive:
            members = [
                (item.filename, hashlib.sha256(archive.read(item)).hexdigest())
                for item in archive.infolist() if not item.is_dir()
            ]
    except (BadZipFile, OSError, RuntimeError):
        return attachment["sha256"]
    return hashlib.sha256(_canonical(sorted(members))).hexdigest()


def select_renditions(
    attachments: list[dict[str, Any]], version_dir: Path | None = None,
) -> list[dict[str, Any]]:
    groups: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for item in attachments:
        groups.setdefault((_normalized_stem(item["original_name"]), item["role"]), []).append(item)
    eligible = []
    for _, group in sorted(groups.items()):
        best_format: dict[str, int] = {}
        for item in group:
            stem = Path(item["original_name"]).stem
            rank = LAW_ATTACHMENT_FORMAT_RANK[item["format"]]
            best_format[stem] = min(best_format.get(stem, rank), rank)
        eligible.extend(item for item in sorted(group, key=lambda item: item["ordinal"])
                        if LAW_ATTACHMENT_FORMAT_RANK[item["format"]] == best_format[Path(item["original_name"]).stem])
    seen: set[tuple[str, str, str]] = set()
    ordinals = set()
    role_formats = Counter((item["role"], item["format"]) for item in eligible)
    for item in sorted(eligible, key=lambda item: item["ordinal"]):
        role, fmt = item["role"], item["format"]
        content = item["sha256"]
        if version_dir is not None and fmt == "hwpx" and role_formats[role, fmt] > 1:
            try:
                content = _rendition_content(_attachment_path(version_dir, item), item)
            except RuntimeError:
                pass
        signature = role, fmt, content
        if signature not in seen:
            ordinals.add(item["ordinal"])
            seen.add(signature)
    return [item for item in eligible if item["ordinal"] in ordinals]


def _stored_attachment_path(version_dir: Path, attachment: dict[str, Any]) -> Path:
    path = version_dir / attachment["stored_name"]
    if path.parent != version_dir or not path.is_file():
        raise RuntimeError(f"첨부파일 경로가 잘못되었거나 파일이 없습니다: {path}")
    return path


def _attachment_path(version_dir: Path, attachment: dict[str, Any]) -> Path:
    path = _stored_attachment_path(version_dir, attachment)
    hasher = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            hasher.update(chunk)
    digest = hasher.hexdigest()
    if digest != attachment["sha256"] or path.stat().st_size != attachment["size"]:
        raise RuntimeError(f"첨부파일 SHA-256 또는 크기가 일치하지 않습니다: {path}")
    return path


def _verified_attachment(version_dir: Path, attachment: dict[str, Any]) -> tuple[Path, bytes]:
    path = _stored_attachment_path(version_dir, attachment)
    content = path.read_bytes()
    if hashlib.sha256(content).hexdigest() != attachment["sha256"] or len(content) != attachment["size"]:
        raise RuntimeError(f"첨부파일 SHA-256 또는 크기가 일치하지 않습니다: {path}")
    return path, content


def with_source_paragraphs(document: dict, raw: Path) -> dict:
    ordinals = {entry["attachment_ordinal"] for entry in document["entries"] if needs_source_paragraphs(entry)}
    if not ordinals:
        return document
    from drug_criteria.parsing.documents import source_paragraph_text

    version = document["version"]
    legacy = raw / f"{version['시행일자']}_{version['발령번호'].replace('/', '-')}"
    sequence = quote(version["행정규칙일련번호"], safe="")
    directories = (legacy.with_name(f"{legacy.name}_{sequence}"), legacy)
    attachments = []
    for attachment in document.get("attachments", ()):
        if attachment["ordinal"] in ordinals and attachment.get("format") in {"hwp", "hwpx"}:
            for directory in directories:
                try:
                    path, content = _verified_attachment(directory, attachment)
                    evidence = paragraph_evidence(source_paragraph_text(path, content))
                except (OSError, RuntimeError):
                    continue
                attachment = {**attachment, "source_paragraphs": evidence}
                break
            else:
                raise SourceParagraphError(
                    f"고시 {version['발령번호']}의 첨부 문단을 확인할 수 없습니다. "
                    f"첨부파일을 확인한 뒤 `python ingest.py`를 실행하세요. 첨부파일은 {attachment['stored_name']}입니다."
                )
        attachments.append(attachment)
    return {**document, "attachments": attachments}
