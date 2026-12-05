from __future__ import annotations

import hashlib
import json
import re
from collections import defaultdict
from pathlib import Path
from typing import Iterable

from drug_criteria.storage.class_names import resolve_class_headings
from drug_criteria.infra.common import has_credential_query, is_official_https_url, validate_notice_dates
from drug_criteria.contracts.criteria_constants import CRITERIA_SCHEMA_VERSION, RE_ANNEX_START, RE_PUMMYEONG, norm_title
from drug_criteria.sources.law.renditions import _fingerprint, select_renditions
from drug_criteria.parsing.documents import PARSER_VERSION, ExtractionError, RhwpVersionError, extract_document, reviewed_qa_body
from drug_criteria.parsing.shared_qa import attachment_records, plan_blocks
from drug_criteria.storage.qa_sources import load_qa_reviews, standalone_qa_metadata, with_qa_attachments
from drug_criteria.storage.shared_qa import load_records
from drug_criteria.contracts.text_normalization import normalize_punctuation
from drug_criteria.verify.outline import outline_checks
from drug_criteria.verify.tables import _verify_table_attachment, table_errors, verify_attachment_cells, verify_line_cells


MAX_TITLE_CHARS = 200
MAX_PRODUCT_LIST_TITLE_CHARS = 400
UNBALANCED_SOURCE_TITLES = frozenset({
    ("2100000232082", "c0804889354b803a880da007b8e0421922bed0638fdcd87657d88094484ac79f",
     "Valganciclovir 경구제 (품명: 발싸이트정450밀리그람 등, 발싸이트액제용분말))"),
})
RE_ITEM_HEADER_LINE = re.compile(r"^\[(\d{3}|일반원칙)\]$")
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


def _validate_normalized_links(value: object, reviewed_urls=frozenset()) -> None:
    if isinstance(value, list):
        for child in value:
            _validate_normalized_links(child, reviewed_urls)
    if isinstance(value, dict):
        for field, child in value.items():
            if field not in LINK_DOMAINS:
                _validate_normalized_links(child, reviewed_urls)
                continue
            if field == "source_url" and isinstance(child, str) and child in reviewed_urls:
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


def _notice_list_errors(metas: dict[str, dict], data: Path) -> list[str]:
    path = data / "versions.json"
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


def _normalized_provenance(document: dict, meta: dict, version_dir: Path, *, extract=extract_document,
                           qa_records=None, qa_warnings=None) -> None:
    if qa_records is None:
        qa_records = load_records()
    if (document.get("schema_version") != CRITERIA_SCHEMA_VERSION or document.get("parser_version") != PARSER_VERSION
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
        if (record.get("qa_source") != attachment.get("qa_source")
                or any(key not in record or record[key] != value for key, value in attachment.items())):
            raise ValueError(f"첨부파일 출처가 원본 매니페스트와 다릅니다: {ordinal}")
        selected = ordinal in selected_ordinals
        statuses = {"complete"} if selected else {"not_selected"}
        if selected and attachment["role"] not in REQUIRED_ROLES and "qa_source" not in attachment:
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
    notice = meta["version"].get("발령번호")
    for ordinal, attachment in source.items():
        entries = entries_by_attachment[ordinal]
        record = parsed[ordinal]
        is_annex = attachment["role"] == "annex"
        matches = attachment_records(qa_records, notice, attachment)
        if is_annex and ordinal in selected_ordinals:
            _verify_table_attachment(version_dir, attachment, record, entries, extract=extract,
                                     qa_records=matches, qa_warnings=qa_warnings, notice=notice)
        elif any("shared_qa" in entry for entry in entries):
            raise ValueError(f"별지 외 항목에 공통 질의응답 출처가 있습니다: 첨부 {ordinal}")
        elif "qa_source" in attachment and ordinal in selected_ordinals:
            try:
                expected = reviewed_qa_body(version_dir / attachment["stored_name"], attachment, extract=extract)
            except ExtractionError as exc:
                raise ValueError(f"질의응답 원본을 다시 읽지 못했습니다: 첨부 {ordinal} ({exc})") from exc
            title = attachment["original_name"]
            identity = f"__{attachment['role']}__{attachment['sha256']}"
            if (entries != [{"action": attachment["role"], "class_no": "", "class_header": "",
                             "title": title, **expected, "attachment_ordinal": ordinal,
                             "attachment_sha256": attachment["sha256"], "block_identity": identity}]
                    or record.get("table_count", 0) != len(expected.get("tables", ()))):
                raise ValueError(f"질의응답의 본문 또는 표가 원본과 다릅니다: 첨부 {ordinal}")
        elif (record.get("table_count", 0) or record.get("unattached_tables")
              or any(entry.get("tables") or "source_body" in entry for entry in entries)):
            raise ValueError(f"선택된 별지 외 첨부에 정규화된 표 항목이 있습니다: 첨부 {ordinal}")
        elif record["parser_status"] == "complete":
            if attachment["format"] != "pdf" or attachment["role"] in {"notice", "comparison"}:
                verify_attachment_cells(version_dir, attachment, record, entries, extract=extract)
        elif "cell_tables" in record:
            raise ValueError(f"파싱이 완료되지 않은 첨부에 표·셀 위치가 있습니다: 첨부 {ordinal}")
        if is_annex and ordinal not in selected_ordinals and qa_warnings is not None:
            try:
                text = extract(version_dir / attachment["stored_name"], attachment["format"], annex=True)
            except RhwpVersionError:
                raise
            except ExtractionError as exc:
                text = ""
                qa_warnings.append(f"{notice}호 첨부 {ordinal} ({attachment['stored_name']}): 질의응답을 확인할 수 없습니다 ({exc})")
            plan_blocks(text, (), matches, {}, {}, notice, attachment, qa_warnings)
        verify_line_cells(record, entries)


def validate_law(
    raw: Path, normalized_path: Path, data: Path, outline_warnings: list[str] | None, *,
    outline_infos: list[str] | None = None, check_outline=outline_checks, extract=extract_document,
) -> tuple[list[str], dict[str, dict]]:
    try:
        qa_records = load_records()
        reviews = load_qa_reviews(data)
    except (OSError, ValueError) as exc:
        return [str(exc)], {}
    errors: list[str] = []
    metas: dict[str, dict] = {}
    source_dirs: dict[str, Path] = {}
    originals = [(path, None) for path in sorted(raw.glob("*/meta.json"))]
    standalone = standalone_qa_metadata(raw, reviews)
    originals.extend((folder / "meta.json", meta) for folder, meta in standalone.values())
    for meta_path, extra in originals:
        try:
            meta = extra if extra is not None else json.loads(meta_path.read_text(encoding="utf-8"))
            if meta.get("schema_version") != 1 or meta.get("complete") is not True:
                raise ValueError("schema-v1 매니페스트 형식에 맞지 않습니다")
            meta = with_qa_attachments(meta, reviews)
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

    if reviews.keys() - metas.keys():
        errors.append("이용 검토 기록의 연결 고시가 없습니다")
    errors.extend(_notice_list_errors(metas, data))
    normalized: dict[str, dict] = {}
    for path in sorted(normalized_path.glob("*.json")) if normalized_path.exists() else []:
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
            reviewed_urls = {attachment["source_url"] for attachment in metas[sequence]["attachments"]
                             if "qa_source" in attachment}
            _validate_normalized_links(document, reviewed_urls)
            _normalized_provenance(document, metas[sequence], source_dirs[sequence], extract=extract,
                                   qa_records=qa_records, qa_warnings=outline_warnings)
            tree_errors, tree_warnings = check_outline(document, infos=outline_infos)
            errors.extend(f"{path}: {error}" for error in tree_errors)
            if outline_warnings is not None:
                outline_warnings.extend(tree_warnings)
            errors.extend(table_errors(document))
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
    return errors, normalized


def _published_hira_rows(documents, data: Path, *, required: bool = False) -> tuple[list[dict], list[str]]:
    try:
        from drug_criteria.verify.hira_snapshot import select_baselines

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
