from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
from zipfile import ZipFile

from drug_criteria.infra.checked_files import write_checked_json
from drug_criteria.infra.common import api_json, attachment_role, require_oc, validate_notice_dates
from drug_criteria.sources.law.benefit import clean_attachment_url, notice_order
from drug_criteria.sources.law.drug import (
    SVC_URL, attachment_pairs, download_attachment, format_for_name, list_versions,
    validate_payload, version_metadata,
)


NOTICES = {
    "mohw_stem_cell": ("28453", "조혈모세포이식"),
    "mohw_ventricular_assist": ("65226", "심실 보조장치 치료술"),
    "mohw_selective_benefit": ("43592", "선별급여 지정 및 실시"),
    "mohw_copay_exception": ("36368", "본인일부부담금 산정특례"),
    "mohw_drug_price": ("26307", "약제 급여 목록 및 급여 상한금액표"),
}
PRICE_FORMATS = {"xlsx", "zip"}
DOCUMENT_FORMATS = {"hwp", "hwpx", "hml", "pdf", "zip"}


def price_document(name):
    return format_for_name(name) in {"hwp", "hwpx", "hml"} and attachment_role(name) not in {
        "reason", "qa", "comparison",
    }


def has_workbook(files, folder):
    for row in files:
        if row.get("format") == "xlsx":
            return True
        if row.get("format") == "zip":
            with ZipFile(folder / row["stored_name"]) as archive:
                if any(Path(name).suffix.lower() == ".xlsx" and not name.startswith("__MACOSX/")
                       for name in archive.namelist()):
                    return True
    return False


def as_list(value):
    return value if isinstance(value, list) else [value] if value else []


def attachment_valid(row, folder):
    if "stored_name" not in row:
        return False
    path = folder / row["stored_name"]
    if path.parent != folder or path.name != row["stored_name"]:
        return False
    try:
        return validate_payload(path, row["format"]) == (row["size"], row["sha256"])
    except (ValueError, OSError):
        return False


def collect_file(folder, ordinal, url, name, formats, *, detect_format=False):
    source = {"ordinal": ordinal, "original_name": name, "source_url": clean_attachment_url(url)}
    if not detect_format and format_for_name(name) not in formats:
        return dict(source, error="unsupported_attachment")
    try:
        row, temporary = download_attachment(folder, ordinal, url, name, extra_formats=formats,
                                             detect_format=detect_format)
    except RuntimeError:
        return dict(source, error="download_failed")
    except ValueError:
        return dict(source, error="invalid_attachment")
    temporary.replace(folder / row["stored_name"])
    return dict(row, source_url=source["source_url"])


def collect_version(folder, rule, version, formats):
    seq = version["행정규칙일련번호"]
    if not seq.isascii() or not seq.isdecimal():
        raise ValueError("잘못된 행정규칙 일련번호")
    folder = folder / seq
    manifest = folder / "meta.json"
    if manifest.exists():
        cached = json.loads(manifest.read_text(encoding="utf-8"))
        if (cached["version"] == version and
                all(row.get("error") == "unsupported_attachment" or attachment_valid(row, folder)
                    for row in cached["attachments"] + cached["annexes"]) and
                (formats != PRICE_FORMATS or has_workbook(cached["attachments"], folder) or
                 all(row.get("error") != "unsupported_attachment" or not price_document(row["original_name"])
                     for row in cached["attachments"]))):
            return
    service = api_json(SVC_URL, {"OC": require_oc(), "target": "admrul", "type": "JSON", "ID": seq})
    detail = service["AdmRulService"]
    info = detail["행정규칙기본정보"]
    detail_version = version_metadata(info)
    comparable = {key: str(value).strip() for key, value in version.items()}
    if info["행정규칙ID"] != rule or {key: str(value).strip() for key, value in detail_version.items()} != comparable:
        raise ValueError(f"목록과 상세의 판 정보가 일치하지 않습니다 ({seq})")
    folder.mkdir(exist_ok=True)
    attachments = detail.get("첨부파일") or {}
    pairs = attachment_pairs(attachments.get("첨부파일링크"), attachments.get("첨부파일명"))
    files = [collect_file(folder, ordinal, url, name, formats) for ordinal, url, name in pairs]
    if formats == PRICE_FORMATS and not has_workbook(files, folder):
        files = [collect_file(folder, ordinal, url, name, DOCUMENT_FORMATS) if price_document(name) else row
                 for (ordinal, url, name), row in zip(pairs, files, strict=True)]
    annexes = []
    annex_items = as_list((detail.get("별표") or {}).get("별표단위")) if formats != PRICE_FORMATS else []
    for ordinal, annex in enumerate(annex_items, 1):
        if annex.get("별표구분") != "별표":
            continue
        record = {"ordinal": ordinal, "key": annex["별표키"], "title": annex["별표제목"],
                  "text": annex.get("별표내용", [])}
        link = annex.get("별표서식파일링크")
        if link:
            _, url, _ = attachment_pairs(link, "별표.hwp")[0]
            record.update(collect_file(folder, ordinal, url, f"annex-{ordinal}", formats, detect_format=True))
        else:
            record["error"] = "missing_attachment_link"
        annexes.append(record)
    write_checked_json(manifest, {
        "version": version, "attachments": files, "annexes": annexes,
        "articles": as_list(detail.get("조문내용")),
        "supplement": (detail.get("부칙") or {}).get("부칙내용", ""),
    })


def collect(folder, series, workers):
    rule, query = NOTICES[series]
    folder.mkdir(parents=True, exist_ok=True)
    versions = sorted(
        map(version_metadata, list_versions(rule_id=rule, query=query, first_effective="")),
        key=notice_order,
    )
    if not versions:
        raise ValueError(f"고시 연혁이 비어 있습니다 ({rule})")
    for version in versions:
        validate_notice_dates(version)
    with ThreadPoolExecutor(max_workers=workers) as pool:
        formats = PRICE_FORMATS if series == "mohw_drug_price" else DOCUMENT_FORMATS
        for _ in pool.map(lambda version: collect_version(folder, rule, version, formats), versions):
            pass
    write_checked_json(folder / "versions.json", versions)
