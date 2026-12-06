import argparse
import hashlib
import json
import os
import re
import sys
import tempfile
import time
import urllib.parse
import zipfile
from xml.etree.ElementTree import iterparse, ParseError
from pathlib import Path

from drug_criteria.infra.common import (
    LAW_ATTACHMENT_FORMAT_RANK, RAW, RULE_NAME, api_json, atomic_json, attachment_role,
    checked_validators, credential_free_url, http_get, is_official_https_url, parse_changes_since, parse_url_query,
    redact_text, require_oc, supported_attachment_type,
)

from drug_criteria.infra.pagination import checked_pages

LIST_URL = "https://www.law.go.kr/DRF/lawSearch.do"
SVC_URL = "https://www.law.go.kr/DRF/lawService.do"
RULE_ID = "37382"
FIRST_EFFECTIVE = "20180101"
VERSION_FIELDS = ("행정규칙일련번호", "시행일자", "발령일자", "발령번호", "행정규칙명")
ZIP_FORMATS = {"hwpx", "docx", "xlsx", "zip"}
CFB_SIGNATURE = bytes.fromhex("D0CF11E0A1B11AE1")


def filter_versions(versions: list[dict], changes_since: str | None) -> list[dict]:
    """시행일자가 changes_since 이상인 버전만 남긴다(포함)."""
    if not changes_since:
        return versions
    return [it for it in versions if it["시행일자"] >= changes_since]


def version_metadata(item: dict) -> dict:
    return {field: item.get(field, "") for field in VERSION_FIELDS}


def validate_detail_version(detail, rule, version):
    info = detail.get("행정규칙기본정보") if isinstance(detail, dict) else None
    if (not isinstance(info, dict) or str(info.get("행정규칙ID", "")).strip() != str(rule)
            or {key: str(value).strip() for key, value in version_metadata(info).items()}
            != {key: str(value).strip() for key, value in version_metadata(version).items()}):
        raise ValueError(f"목록과 상세의 판 정보가 일치하지 않습니다 ({version['행정규칙일련번호']})")


def safe_filename(name: str, ordinal: int) -> str:
    base = Path(name).name or f"attachment-{ordinal}"
    base = re.sub(r'[\\/:*?"<>|\x00-\x1f]', "_", base).strip(" .")
    return f"{ordinal:03d}_{base or f'attachment-{ordinal}'}"


def format_for_name(name: str) -> str:
    return Path(name).suffix.lower().lstrip(".") or "unknown"


def is_hwpml(path: Path) -> bool:
    try:
        with path.open("rb") as stream:
            _, root = next(iterparse(stream, events=("start",)))
        return root.tag == "HWPML"
    except (ParseError, StopIteration):
        return False


def validate_payload(path: Path, fmt: str) -> tuple[int, str]:
    size = path.stat().st_size
    if not size:
        raise ValueError("첨부파일 내용이 비어 있습니다")
    with path.open("rb") as source:
        header = source.read(8)
    if fmt == "pdf" and not header.startswith(b"%PDF-"):
        raise ValueError("첨부파일이 .pdf 형식이 아닙니다")
    if fmt in ZIP_FORMATS:
        if not zipfile.is_zipfile(path):
            raise ValueError(f"첨부파일이 .{fmt} 형식이 아닙니다")
    if fmt == "hwp" and not header.startswith(CFB_SIGNATURE):
        raise ValueError("첨부파일이 .hwp 형식이 아닙니다")
    if fmt == "hml" and not is_hwpml(path):
        raise ValueError("첨부파일이 HWPML 형식이 아닙니다")
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for block in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(block)
    return size, digest.hexdigest()


def completed_meta_valid(meta_path: Path, item: dict, *, extra_formats=()) -> bool:
    try:
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        if not isinstance(meta, dict) or meta.get("schema_version") != 1 or meta.get("complete") is not True:
            return False
        if meta.get("version") != version_metadata(item):
            return False
        attachments = meta.get("attachments")
        if not isinstance(attachments, list) or not attachments:
            return False
        ordinals = set()
        for attachment in attachments:
            if not completed_attachment_valid(meta_path, attachment, extra_formats=extra_formats):
                return False
            ordinal = attachment["ordinal"]
            if ordinal in ordinals:
                return False
            ordinals.add(ordinal)
        return True
    except (OSError, ValueError, TypeError, json.JSONDecodeError, zipfile.BadZipFile):
        return False


def completed_attachment_valid(meta_path, attachment, *, extra_formats=()):
    required = {"ordinal", "source_url", "original_name", "stored_name", "format",
                "role", "size", "sha256", "status"}
    if not isinstance(attachment, dict) or set(attachment) - {"validators"} != required or attachment["status"] != "complete":
        return False
    if type(attachment["ordinal"]) is not int:
        return False
    try:
        checked_validators(attachment.get("validators", {}))
        if credential_free_url(attachment["source_url"]) != attachment["source_url"]:
            return False
        if not supported_attachment_type(attachment, extra_formats=extra_formats):
            return False
        stored_name = attachment["stored_name"]
        if not isinstance(stored_name, str) or Path(stored_name).name != stored_name:
            return False
        path = meta_path.parent / stored_name
        if path.is_symlink() or not path.is_file():
            return False
        size, digest = validate_payload(path, attachment["format"])
        return size == attachment["size"] and digest == attachment["sha256"]
    except (OSError, ValueError, TypeError, zipfile.BadZipFile):
        return False


def list_search_items(query, request_json, address=LIST_URL):
    oc = require_oc()
    for nw in (1, 2):
        def fetch(page, _retry):
            j = request_json(address, {
                "OC": oc, "target": "admrul", "type": "JSON", "nw": nw,
                "query": query, "display": 100, "page": page, "sort": "efdes",
            })
            body = j.get("AdmRulSearch")
            if not isinstance(body, dict) or "totalCnt" not in body:
                raise ValueError("법제처 고시 목록의 전체 건수가 없습니다")
            page_items = body.get("admrul", [])
            if isinstance(page_items, dict):
                page_items = [page_items]
            if not isinstance(page_items, list):
                raise ValueError("법제처 고시 목록 형식이 올바르지 않습니다")
            total = body["totalCnt"]
            if isinstance(total, str) and re.fullmatch(r"[0-9]+", total):
                total = int(total)
            rows = []
            for item in page_items:
                serial = str(item.get("행정규칙일련번호", "")) if isinstance(item, dict) else ""
                if not serial.isdecimal():
                    raise ValueError(f"법제처 고시 목록의 일련번호가 올바르지 않습니다 ({nw}, {page})")
                rows.append((serial, item))
            return total, page, None, rows

        _, rows = checked_pages(fetch, 100, f"법제처 고시 목록 {nw}")
        yield from rows


def list_versions(*, rule_id=RULE_ID, query=RULE_NAME.removesuffix("(약제)"),
                  first_effective=FIRST_EFFECTIVE) -> list[dict]:
    versions = (
        item for item in list_search_items(query, api_json)
        if str(item.get("행정규칙ID")) == rule_id and item.get("시행일자", "") >= first_effective
    )
    seen: dict[str, dict] = {}
    for it in versions:
        seq = it["행정규칙일련번호"]
        if seq in seen and version_metadata(seen[seq]) != version_metadata(it):
            raise ValueError(f"원본 일련번호 {seq}의 메타데이터가 서로 다릅니다")
        seen.setdefault(seq, it)
    uniq = list(seen.values())
    uniq.sort(key=lambda x: (x["시행일자"], x["발령일자"], x["행정규칙일련번호"]))
    return uniq


def attachment_pairs(links: object, names: object) -> list[tuple[int, str, str]]:
    links = [links] if isinstance(links, str) else list(links or [])
    names = [names] if isinstance(names, str) else list(names or [])
    if len(links) != len(names):
        raise ValueError(f"첨부파일 링크와 이름의 개수가 다릅니다: 링크 {len(links)}개, 이름 {len(names)}개")
    unique: list[tuple[int, str, str]] = []
    seen = set()
    for ordinal, (link, name) in enumerate(zip(links, names), start=1):
        full_url = link if link.startswith(("http://", "https://")) else urllib.parse.urljoin("https://www.law.go.kr", link)
        parts, _ = parse_url_query(full_url)
        host = (parts.hostname or "").casefold()
        if parts.scheme == "http" and (host == "law.go.kr" or host.endswith(".law.go.kr")):
            parts = parts._replace(scheme="https")
        full_url = parts._replace(netloc=parts.netloc.rsplit("@", 1)[-1]).geturl()
        source_url = credential_free_url(full_url)
        if not is_official_https_url(source_url, "law.go.kr", subdomains=True):
            raise ValueError("신뢰할 수 없는 첨부파일 URL입니다")
        key = (source_url, name)
        if key not in seen:
            seen.add(key)
            unique.append((ordinal, full_url, name))
    return unique


def detected_document_format(path: Path, *, allow_hwpml=False) -> str:
    with path.open("rb") as source:
        header = source.read(8)
    if header.startswith(CFB_SIGNATURE):
        return "hwp"
    if header.startswith(b"%PDF-"):
        return "pdf"
    if zipfile.is_zipfile(path):
        with zipfile.ZipFile(path) as archive:
            if "Contents/content.hpf" in archive.namelist():
                return "hwpx"
    if allow_hwpml and is_hwpml(path):
        return "hml"
    raise ValueError("첨부 문서 형식을 확인할 수 없습니다")


def download_attachment(vdir: Path, ordinal: int, url: str, name: str, *, extra_formats=(),
                        detect_format=False, refresh=None, reason=None, conditional=None):
    fmt = format_for_name(name)
    if not detect_format and fmt not in LAW_ATTACHMENT_FORMAT_RANK and fmt not in extra_formats:
        raise ValueError("지원하지 않는 첨부파일 형식입니다")
    source_url = credential_free_url(url)
    validators = {}
    if refresh is not None:
        refresh.requested(reason)
        try:
            response = http_get(url, conditional=conditional, include_validators=True)
        finally:
            time.sleep(0.3)
        if response is None:
            return None
        body, validators = response
        refresh.received(reason, len(body))
    fd, temporary_name = tempfile.mkstemp(prefix=".download-", suffix=".tmp", dir=vdir)
    try:
        with os.fdopen(fd, "wb") as temporary:
            if refresh is None:
                try:
                    body = http_get(url)
                finally:
                    time.sleep(0.3)
            temporary.write(body)
        temporary = Path(temporary_name)
        if detect_format:
            fmt = detected_document_format(temporary, allow_hwpml="hml" in extra_formats)
            name = f"{name}.{fmt}"
        elif fmt == "hwp" and "hml" in extra_formats:
            with temporary.open("rb") as source:
                header = source.read(8)
            if not header.startswith(CFB_SIGNATURE) and is_hwpml(temporary):
                fmt = "hml"
        size, digest = validate_payload(temporary, fmt)
    except Exception:
        Path(temporary_name).unlink(missing_ok=True)
        raise
    return {
        "ordinal": ordinal, "source_url": source_url,
        "original_name": name, "stored_name": safe_filename(name, ordinal), "format": fmt,
        "role": attachment_role(name), "size": size, "sha256": digest, "status": "complete",
        **({"validators": validators} if validators else {}),
    }, temporary


def _version_dir(it: dict) -> Path:
    seq = it["행정규칙일련번호"]
    legacy = RAW / f"{it['시행일자']}_{it['발령번호'].replace('/', '-')}"
    distinct = legacy.with_name(f"{legacy.name}_{urllib.parse.quote(seq, safe='')}")
    if distinct.exists():
        return distinct
    try:
        meta = json.loads((legacy / "meta.json").read_text(encoding="utf-8"))
        owner = meta["version"]["행정규칙일련번호"]
    except (FileNotFoundError, KeyError, TypeError, ValueError):
        return legacy
    return legacy if owner == seq else distinct


def fetch_version(it: dict, reconcile: bool = False) -> None:
    seq = it["행정규칙일련번호"]
    vdir = _version_dir(it)
    meta_p = vdir / "meta.json"
    if not reconcile and meta_p.exists() and completed_meta_valid(meta_p, it):
        return
    oc = require_oc()
    try:
        j = api_json(SVC_URL, {"OC": oc, "target": "admrul", "ID": seq, "type": "JSON"})
    finally:
        time.sleep(0.2)
    svc = j.get("AdmRulService") if isinstance(j, dict) else None
    if not isinstance(svc, dict):
        raise RuntimeError("법제처 상세 응답에 유효한 AdmRulService 정보가 없습니다")
    att = svc.get("첨부파일", {}) or {}
    pairs = attachment_pairs(att.get("첨부파일링크", []), att.get("첨부파일명", []))
    if not pairs:
        raise ValueError("첨부파일이 없습니다")
    vdir.mkdir(parents=True, exist_ok=True)
    staged: list[tuple[dict, Path]] = []
    try:
        for ordinal, link, name in pairs:
            staged.append(download_attachment(vdir, ordinal, link, name))
        for attachment, temporary in staged:
            os.replace(temporary, vdir / attachment["stored_name"])
        attachments = [attachment for attachment, _ in staged]
        atomic_json(meta_p, {
            "schema_version": 1, "complete": True, "version": version_metadata(it),
            "attachments": attachments,
        })
    finally:
        for _, temporary in staged:
            temporary.unlink(missing_ok=True)
    print(f"[완료] {it['시행일자']} 고시 제{it['발령번호']}호  첨부파일={len(attachments)}개")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=0, help="최신 N개 버전만")
    ap.add_argument("--reconcile", action="store_true", help="원격 첨부파일을 다시 내려받고 해시를 검증")
    ap.add_argument("--changes-since", help="지정일(YYYYMMDD)부터 시행된 버전을 다시 내려받고 검증")
    args = ap.parse_args()

    if args.changes_since:
        try:
            parse_changes_since(args.changes_since)
        except ValueError as exc:
            ap.error(str(exc))

    versions = list_versions()
    if not versions:
        raise SystemExit("API가 대상 연혁의 고시 버전을 반환하지 않았습니다")
    print(f"연혁 총 {len(versions)}건 (시행 {versions[0]['시행일자']} ~ {versions[-1]['시행일자']})")
    atomic_json(RAW.parent / "versions.json", [version_metadata(version) for version in versions])

    targets = filter_versions(versions, args.changes_since)
    if args.limit:
        targets = targets[-args.limit:]
    reconcile = args.reconcile or bool(args.changes_since)
    failures = []
    for it in targets:
        try:
            fetch_version(it, reconcile=reconcile)
        except Exception as e:  # noqa: BLE001
            failures.append(it)
            print(f"[실패] {it['시행일자']} {it['발령번호']}: {redact_text(str(e))}", file=sys.stderr)
    if failures:
        raise SystemExit(f"{len(failures)}개 버전을 처리하지 못했습니다")


if __name__ == "__main__":
    main()
