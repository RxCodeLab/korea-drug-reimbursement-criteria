from __future__ import annotations

from drug_criteria.contracts.criterion_text import criterion_text
from drug_criteria.contracts.site_series import SERIES_FIELDS


def annex_documents(documents: list[dict]) -> list[dict]:
    prepared = []
    for document in documents:
        attachments = {item["ordinal"]: item for item in document.get("attachments", ())}
        entries = [criterion_text(entry, attachments.get(entry.get("attachment_ordinal"), {}))
                   for entry in document["entries"] if not entry["class_no"] and entry.get("tables")]
        if entries:
            prepared.append({**document, "entries": entries})
    return prepared


def criteria_groups(documents: list[dict]) -> list[list[dict]]:
    groups: dict[str, list[dict]] = {}
    for document in documents:
        version = document["version"]
        attachments = {item["ordinal"]: item for item in document.get("attachments", ())}
        for entry in document["entries"]:
            if not entry["class_no"]:
                continue
            entry = criterion_text(entry, attachments.get(entry.get("attachment_ordinal"), {}))
            groups.setdefault(entry["block_identity"], []).append({
                "identity": entry["block_identity"],
                "title": entry["title"],
                "class_no": entry["class_no"],
                **({"matching_title": entry["matching_title"]} if "matching_title" in entry else {}),
                "class_header": entry["class_header"],
                "action": entry["action"],
                "body": entry["body"],
                **({"source_body": entry["source_body"]} if "source_body" in entry else {}),
                **({"tables": entry["tables"]} if entry.get("tables") else {}),
                "effective_date": version["시행일자"],
                "notice_date": str(version.get("발령일자") or ""),
                "notice_number": version["발령번호"],
                **{field: entry[field] for field in SERIES_FIELDS if field in entry},
                "sequence": version["행정규칙일련번호"],
                "attachment_ordinal": entry.get("attachment_ordinal"),
                "attachment_sha256": entry.get("attachment_sha256"),
                **({"hira_url": entry["hira_url"]} if "hira_url" in entry else {}),
            })
    ordered = [
        sorted(items, key=lambda r: (r["effective_date"], r["sequence"]), reverse=True)
        for items in groups.values()
    ]
    ordered.sort(key=lambda items: items[0]["title"].casefold())
    return ordered
