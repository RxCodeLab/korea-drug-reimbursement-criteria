from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from functools import partial
from hashlib import sha256
from zipfile import BadZipFile

from drug_criteria.infra.common import file_sha256, validate_notice_dates
from drug_criteria.l1.adjacent import source_for
from drug_criteria.parsing.documents import ExtractionError
from drug_criteria.parsing.drug_price import PARSER_VERSION, parse_document, parse_workbook, workbook_streams
from drug_criteria.sources.law.adjacent import attachment_valid, price_document
from drug_criteria.sources.law.benefit import notice_order
from drug_criteria.storage.l1 import read_json, write_jsonl


SERIES = "mohw_drug_price"
PRICE_LABELS = {
    "deleted": "급여 목록 삭제", "not_billable": "산정 불가", "listed_no_price": "급여",
    "not_covered": "비급여", "suspended": "급여 중지",
}


def parse_price_notice(version, folder):
    meta = folder / version["행정규칙일련번호"] / "meta.json"
    manifest = read_json(meta)
    if manifest["version"] != version:
        raise ValueError("약가 고시 판 정보와 첨부 목록이 일치하지 않습니다")
    manifest_hash = file_sha256(meta)
    rows, issues = [], []

    def source(locator, attachment=None):
        return dict(source_for(version, locator, manifest_hash, attachment),
                    kind="drug_price", parser_version=PARSER_VERSION)

    def issue(reason, locator, attachment=None, **details):
        issues.append(dict(series=SERIES, reason=reason, effective=version["시행일자"],
                           source=source(locator, attachment), **details))

    workbooks = 0
    for attachment in manifest["attachments"]:
        fmt = attachment.get("format")
        locator = f"첨부 {attachment['ordinal']}"
        if fmt not in {"xlsx", "zip"}:
            if attachment["original_name"].lower().endswith((".xlsx", ".zip")):
                issue(attachment.get("error", "missing_attachment"), locator, attachment)
            continue
        if not attachment_valid(attachment, meta.parent):
            issue("attachment_integrity", locator, attachment)
            continue
        path = meta.parent / attachment["stored_name"]
        try:
            for stream, member in workbook_streams(path, fmt):
                workbooks += 1
                evidence = dict(attachment, **member)
                for sheet, events in parse_workbook(stream, version["시행일자"]):
                    for number, reason, info in events:
                        position = f"{sheet}!{number}" if number else sheet
                        if reason:
                            issue(reason, position, evidence, **info)
                        else:
                            rows.append(dict(info, source=source(position, evidence)))
        except (BadZipFile, OSError, ValueError, KeyError):
            issue("workbook_extraction_failed", locator, attachment)
    if not workbooks:
        supplements = manifest.get("supplement", ())
        if isinstance(supplements, str):
            supplements = [supplements]
        marker = f"부칙 <제{version['발령번호']}호,"
        supplement = "\n".join(part.split(">", 1)[-1] for part in supplements if part.startswith(marker))
        for attachment in manifest["attachments"]:
            if not price_document(attachment["original_name"]):
                continue
            locator = f"첨부 {attachment['ordinal']}"
            if attachment.get("error"):
                issue(attachment["error"], locator, attachment)
                continue
            if not attachment_valid(attachment, meta.parent):
                issue("attachment_integrity", locator, attachment)
                continue
            path = meta.parent / attachment["stored_name"]
            try:
                for position, reason, info in parse_document(path, attachment["format"], attachment["original_name"],
                                                             version["시행일자"], supplement):
                    if reason:
                        issue(reason, position, attachment, **info)
                    else:
                        rows.append(dict(info, source=source(position, attachment)))
            except (ExtractionError, OSError, ValueError, KeyError):
                issue("price_document_extraction_failed", locator, attachment)
    if not rows:
        issue("no_verified_price_rows", "첨부")
    return rows, issues


def row_signature(row):
    return tuple(row.get(key) for key in ("title", "ceiling_krw", "price_status", "grace_until", "grace_ceiling_krw"))


def consolidate_prices(folder, output, workers):
    versions = sorted(read_json(folder / "versions.json"), key=lambda version: notice_order(version)[1:])
    events, issues = {}, []
    counts = Counter()
    for version in versions:
        validate_notice_dates(version)
    with ThreadPoolExecutor(max_workers=workers) as pool:
        for version, (rows, failures) in zip(
            versions, pool.map(partial(parse_price_notice, folder=folder), versions), strict=True,
        ):
            issues.extend(failures)
            candidates = {}
            conflicting = set()
            for row in rows:
                row["status"] = "deleted" if row["action"] == "삭제" else "in_force"
                event_key = row["product_code"], row["valid_from"]
                previous = candidates.setdefault(event_key, row)
                if row_signature(previous) != row_signature(row):
                    conflicting.add(event_key)
                    issues.append(dict(series=SERIES, reason="conflicting_workbook_rows",
                                       effective=row["valid_from"], product_code=row["product_code"],
                                       source=row["source"], competing_source=previous["source"]))
            for key in conflicting:
                candidates.pop(key)
                events.pop(key, None)
            events.update(candidates)
            if candidates:
                counts[version["시행일자"]] += 1

    rows, latest = [], {}
    for (code, effective), event in sorted(events.items()):
        previous = latest.get(code)
        if previous and row_signature(previous) == row_signature(event) and event["action"] != "신설":
            continue
        if previous:
            previous["valid_to"] = effective
        item = f"{SERIES}:{code}"
        title, price = event["title"], event["ceiling_krw"]
        text = f"{title}\n제품코드 {code}\n" + (f"상한금액 {price}원" if price is not None else PRICE_LABELS[event["price_status"]])
        text += f"\n시행일 {effective}"
        if event.get("grace_until"):
            text += f"\n경과기간 종료일 {event['grace_until']}"
        if event.get("grace_ceiling_krw") is not None:
            text += f"\n경과기간 상한금액 {event['grace_ceiling_krw']}원"
        row = dict(event, series=SERIES, item_id=item,
                   revision_id=sha256(f"{item}|{effective}|{text}".encode()).hexdigest()[:16],
                   valid_to=None, supersedes=previous["revision_id"] if previous else None, text=text)
        latest[code] = row
        rows.append(row)
    write_jsonl(output / f"{SERIES}.jsonl", rows, escape_line_breaks=True)
    write_jsonl(output / f"{SERIES}.unplaced.jsonl", issues, escape_line_breaks=True)
    return {"versions": len(versions), "effective_dates": len({row["시행일자"] for row in versions}),
            "versions_with_price_rows": sum(counts.values()), "revisions": len(rows),
            "unplaced": len(issues), "reasons": dict(Counter(row["reason"] for row in issues))}
