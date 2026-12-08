import re
from urllib.parse import urljoin, urlsplit

from drug_criteria.infra.checked_files import safe_url
from drug_criteria.contracts.hira_records import date_provenance, sha256
from drug_criteria.l1.hira_records import record, timeline
from drug_criteria.parsing.hira_dates import notice_no
from drug_criteria.parsing.hira_guideline import (
    ACTION,
    GuidelineBody,
    PARENT,
    REPLACEMENT,
    RETIREMENT,
    deletion_banner,
    effective_date,
    from_attachments,
    guideline_date,
)
from drug_criteria.storage.l1 import read_json, write_jsonl


SERIES = "hira_guideline"


def parse_item(row, raw, announcement=None):
    parser = GuidelineBody(raw.decode("utf-8", errors="replace"))
    body = parser.body()
    if not body:
        raise ValueError("심사지침 상세 본문을 찾을 수 없습니다")
    effective, date_basis = effective_date(
        body, row["reference"], announcement.get("effective_dates", ()) if announcement else ()
    )
    action_match = ACTION.search(body)
    action = {"개정": "변경"}.get(action_match[1], action_match[1]) if action_match else "baseline"
    parent_urls = set()
    for href in parser.hrefs:
        link = urljoin(row["url"], href)
        destination = urlsplit(link)
        if safe_url(link) and (destination.hostname == "www.law.go.kr"
                               or destination.path.endswith("/InsuAdtCrtrPopup.do")):
            parent_urls.add(link)
    parent_refs = sorted(set(PARENT.findall(body)))
    number = notice_no(row["reference"])
    source = {"publisher": "건강보험심사평가원", "notice_no": number,
              **date_provenance((announcement or {}).get("issued"), (announcement or {}).get("posted") or row["posted"]),
              "detail_posted": row["posted"],
              "url": row["url"], "attachment_sha256": sha256(raw),
              "locator": {"selector": "div.view", "portal_id": row["id"], "artifact": row["html"],
                          "media_type": "text/html", "date_basis": date_basis}}
    if announcement:
        source["announcement_url"] = announcement["url"]
        if date_basis == "관련 공고의 단일 시행일":
            source["locator"]["effective_date_source"] = announcement.get("effective_date_source", announcement.get("html"))
    if number is None:
        source["notice_no_unknown"] = True
    banner = deletion_banner(body)
    retirement = RETIREMENT.search(body)
    replacement = retirement or REPLACEMENT.search(body)

    content = REPLACEMENT.sub("", RETIREMENT.sub("", body)).strip()
    if banner:
        content = banner["content"]
    if not content:
        source.update(partial=True, unresolved=["지침 본문 확인 불가"])
    result = record(SERIES, row["id"], effective, row["title"], [row["category"]], content or body, source,
                    "baseline" if action == "삭제" and replacement else action)
    if banner:
        result["replacement"] = {"notice_no": banner["notice_no"], "effective": banner["effective"],
                                 "line": banner["line"], "deleted": True, "banner": True}
    elif replacement:
        line = replacement[0]
        result["replacement"] = {"notice_no": notice_no(line), "effective": guideline_date(line),
                                 "line": body.count("\n", 0, replacement.start()) + 1,
                                 "deleted": retirement is not None}
    if parent_urls or parent_refs:
        result["parent_criteria"] = {"urls": sorted(parent_urls), "references": parent_refs}
    return result


def link_revisions(items, failures):
    by_title = {}
    for item in items:
        by_title.setdefault(re.sub(r"\W+", "", item["title"]), []).append(item)
    canonical = {}
    kept = []
    for item in sorted(items, key=lambda value: (value["valid_from"] or "", value["item_id"])):
        original = item["item_id"]
        alias = canonical.get(original, original)
        replacement = item.pop("replacement", None)
        if replacement:
            boundary = replacement["effective"]
            source = item["source"]
            if (replacement.get("banner") and boundary == item["valid_from"]
                    and replacement["notice_no"] == source["notice_no"]):
                failures.append({"id": original, "url": source["url"], "replacement": replacement,
                                 "reason": "삭제만 알리는 심사지침 게시물"})
                continue
            if replacement["deleted"] and boundary and (not item["valid_from"] or boundary > item["valid_from"]):
                deletion_source = {
                    **source, **date_provenance(), "notice_no": replacement["notice_no"],
                    "notice_no_unknown": replacement["notice_no"] is None,
                    "locator": {**source["locator"], "retirement_line": replacement["line"],
                                "date_basis": "본문 삭제일"},
                }
                deletion_source.pop("start_unknown", None)
                kept.append(record(SERIES, alias, boundary, item["title"], item["path"], "", deletion_source, "삭제"))
            else:
                key = re.sub(r"\W+", "", item["title"])
                candidates = [candidate for candidate in by_title.get(key, ())
                              if boundary and candidate["valid_from"] == boundary
                              and boundary > (item["valid_from"] or "")
                              and (not replacement["notice_no"]
                                   or candidate["source"]["notice_no"] == replacement["notice_no"])]
                if (not replacement["deleted"] and len(candidates) == 1
                        and candidates[0]["item_id"] not in canonical):
                    canonical[candidates[0]["item_id"]] = alias
                else:
                    source.setdefault("unresolved", []).append({"replacement": replacement,
                                             "reason": "후속 심사지침 또는 삭제일 미확정"})
                    failures.append({"id": original, "url": source["url"], "replacement": replacement,
                                     "reason": "본문에 표시된 변경·삭제를 후속 HIRA 항목에 연결하지 못함"})
                    if boundary and boundary > (item["valid_from"] or ""):
                        item["valid_to"] = boundary
                    else:
                        source["end_unknown"] = True
        if original != alias:
            action = "변경" if item["action"] == "baseline" else item["action"]
            converted = record(SERIES, alias, item["valid_from"], item["title"], item["path"],
                               item["text"], item["source"], action)
            item.update({**converted, "valid_to": item["valid_to"]})
        kept.append(item)
    first_seen = set()
    for item in sorted(kept, key=lambda value: (value["valid_from"] or "", value["item_id"])):
        if item["item_id"] not in first_seen and item["action"] == "변경":
            item["source"]["baseline_missing"] = True
        first_seen.add(item["item_id"])
    return kept


def run(raw_dir, output_dir):
    items, failures = [], []
    manifest = read_json(raw_dir / "listings.json")
    announcements = raw_dir / "guideline_amendment.json"
    known_notices = {}
    if announcements.exists():
        for entry in read_json(announcements):
            if entry.get("notice_no"):
                known_notices.setdefault(entry["notice_no"], from_attachments(entry, raw_dir))
    for row in manifest["guideline"]:
        row = {**row, "html": f"guideline/{row['id']}.html"}
        try:
            announcement = known_notices.get(notice_no(row["reference"]))
            item = parse_item(row, (raw_dir / row["html"]).read_bytes(), announcement)
            items.append(item)
            if item["valid_from"] is None:
                failures.append({"id": row["id"], "url": row["url"], "reason": "시행일을 확인할 수 없습니다"})
        except (OSError, ValueError) as exc:
            failures.append({"id": row["id"], "url": row["url"], "reason": str(exc)})
    for row in manifest["guideline_search"]:
        failures.append({"id": row["id"], "url": row["url"],
                         "reason": "게시판 개정 공고를 개별 HIRA 항목 ID에 연결하지 못함"})
    output = timeline(link_revisions(items, failures), failures)
    write_jsonl(output_dir / f"{SERIES}.jsonl", output, compact=True)
    write_jsonl(output_dir / f"{SERIES}.unplaced.jsonl", failures, compact=True)
    print(f"심사지침 L1 {len(output)}건, 미배치 {len(failures)}건")
