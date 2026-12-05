from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from functools import partial
from hashlib import sha256

from drug_criteria.infra.common import file_sha256, validate_notice_dates
from drug_criteria.parsing.adjacent import PARSER_VERSION, annex_tables, article_match, comparable, document_renditions, document_text
from drug_criteria.parsing.documents import ExtractionError
from drug_criteria.sources.law.adjacent import attachment_valid
from drug_criteria.sources.law.benefit import notice_order
from drug_criteria.storage.l1 import read_json, write_jsonl


def source_for(version, locator, manifest_hash, attachment=None):
    seq = version["행정규칙일련번호"]
    source = {
        "notice_no": version["발령번호"], "notice_seq": seq, "promulgated": version["발령일자"],
        "url": f"https://www.law.go.kr/admRulInfoP.do?admRulSeq={seq}", "locator": locator,
        "parser_version": PARSER_VERSION, "kind": "adjacent_notice", "manifest_sha256": manifest_hash,
    }
    if attachment:
        source.update(attachment_ordinal=attachment["ordinal"], attachment_name=attachment["original_name"],
                      attachment_sha256=attachment.get("sha256"), attachment_url=attachment.get("source_url"),
                      attachment_group="annex" if "key" in attachment else "notice")
        if "member" in attachment:
            source.update(archive_member=attachment["member"], archive_member_sha256=attachment["member_sha256"])
    return source


def parse_version(version, *, series, folder):
    path = folder / version["행정규칙일련번호"] / "meta.json"
    data = read_json(path)
    if version != data["version"]:
        raise ValueError("고시 판 정보와 첨부 목록이 일치하지 않습니다")
    fingerprint = file_sha256(path)
    rows, issues = {}, []

    def issue(locator, reason, attachment=None):
        issues.append({"series": series, "reason": reason, "effective": version["시행일자"],
                       "source": source_for(version, locator, fingerprint, attachment)})

    def extract(attachment, locator):
        if attachment.get("error"):
            issue(locator, attachment["error"], attachment)
        elif not attachment_valid(attachment, path.parent):
            issue(locator, "attachment_integrity", attachment)
        else:
            try:
                return document_text(path.parent / attachment["stored_name"], attachment["format"])
            except ExtractionError:
                issue(locator, "extraction_failed", attachment)
        return ""

    def add(key, locator, title, text, attachment, **fields):
        if key in rows:
            raise ValueError(f"고시 내 위치 중복 ({key})")
        rows[key] = {"title": title, "text": text, "source": source_for(version, locator, fingerprint, attachment),
                     **fields}

    number = version["발령번호"].replace("제", "").removesuffix("호")
    pending = []
    for index, article in enumerate(data["articles"], 1):
        article = article.strip()
        identity, _ = article_match(article, ())
        if identity is None:
            issue(f"조문 {index}", "unrecognized_article")
        else:
            pending.append((identity, article))

    candidates = sorted(
        data["attachments"], key=lambda row: ("전문" not in row["original_name"],
                                               number not in row["original_name"],
                                               row.get("format") == "pdf"),
    )
    for attachment in candidates:
        if not pending:
            break
        if attachment.get("role") in {"reason", "qa", "comparison"}:
            continue
        locator = f"첨부 {attachment['ordinal']}"
        if attachment.get("error"):
            issue(locator, attachment["error"], attachment)
            continue
        if not attachment_valid(attachment, path.parent):
            issue(locator, "attachment_integrity", attachment)
            continue
        try:
            for text, member in document_renditions(path.parent / attachment["stored_name"], attachment["format"]):
                rendition = [(dict(attachment, **member), comparable(text))]
                remaining = []
                for identity, article in pending:
                    _, matched = article_match(article, rendition)
                    if matched:
                        add(*identity, article, matched)
                    else:
                        remaining.append((identity, article))
                pending = remaining
                if not pending:
                    break
        except ExtractionError:
            issue(locator, "extraction_failed", attachment)
    for (key, locator, _), article in pending:
        issue(locator, "article_not_verified_in_attachment")
        issues[-1].update(item_key=key, observed_text=article)

    for attachment in data["annexes"]:
        key = f"별표 {attachment['key']}"
        text = extract(attachment, key)
        if not text:
            continue
        fields = {}
        if series in {"mohw_selective_benefit", "mohw_copay_exception"}:
            try:
                fields["tables"] = annex_tables(path.parent / attachment["stored_name"], attachment["format"])
            except (ExtractionError, KeyError):
                issue(key, "annex_table_extraction_failed", attachment)
        add(f"annex-{attachment['key']}", key, attachment["title"].strip(), text, attachment, **fields)
    return rows, issues


def consolidate(series, folder, output, workers=1):
    versions = read_json(folder / "versions.json")
    by_date = {}
    for version in sorted(versions, key=notice_order):
        validate_notice_dates(version)
        by_date[version["시행일자"]] = version
    rows, issues, active, latest = [], [], {}, {}
    parse = partial(parse_version, series=series, folder=folder)
    with ThreadPoolExecutor(max_workers=workers) as pool:
        parsed = pool.map(parse, by_date.values())
        for effective, (entries, failures) in zip(by_date, parsed, strict=True):
            unresolved, confirmed = set(), set()
            for failure in failures:
                key = failure.pop("item_key", None)
                observed_text = failure.pop("observed_text", None)
                prior = active.get(key)
                if (prior and "unverified_from" not in prior["source"] and
                        observed_text is not None and comparable(observed_text) == comparable(prior["text"])):
                    confirmed.add(key)
                    continue
                unresolved.add(failure["source"]["locator"])
                issues.append(failure)
            for key in active.keys() - entries.keys() - confirmed:
                prior = active[key]
                source = prior["source"]
                if source["locator"] in unresolved:
                    source["unverified_from"] = min(effective, source.get("unverified_from", effective))
                else:
                    active.pop(key)["valid_to"] = effective
            for key, entry in entries.items():
                previous = latest.get(key)
                if (key in active and "unverified_from" not in previous["source"]
                        and all(previous.get(field) == entry.get(field) for field in ("title", "text", "tables"))):
                    continue
                if key in active:
                    active[key]["valid_to"] = effective
                identifier = f"{series}:{key}"
                revision = sha256(f"{identifier}|{effective}|{entry['text']}".encode()).hexdigest()[:16]
                row = dict(entry, series=series, item_id=identifier, revision_id=revision, valid_from=effective,
                           valid_to=None, status="in_force", action="변경" if previous else "신설",
                           supersedes=previous["revision_id"] if previous else None)
                latest[key] = active[key] = row
                rows.append(row)
    write_jsonl(output / f"{series}.jsonl", rows, escape_line_breaks=True)
    write_jsonl(output / f"{series}.unplaced.jsonl", issues, escape_line_breaks=True)
    return {"versions": len(versions), "effective_dates": len(by_date), "revisions": len(rows),
            "unplaced": len(issues), "reasons": dict(Counter(row["reason"] for row in issues))}
