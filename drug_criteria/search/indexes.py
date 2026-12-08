from __future__ import annotations

import json
from collections.abc import Callable

from drug_criteria.contracts.criteria_constants import MAX_BODY_CHARS
from drug_criteria.contracts.criterion_text import criterion_text
from drug_criteria.contracts.site_series import SERIES_FIELDS
from drug_criteria.contracts.criterion_codes import criterion_citations, published_citations


BRAND_ALIASES = 3
def name_aliases(names: dict | None) -> str:
    """Extra search text for a criterion from selected permit names.

    The ingredient on the first line and the brands, comma-separated, on the second; the search page
    shows them under the title.
    """
    if not names:
        return ""
    return "\n".join([names["ingredient"], ", ".join(brand for brand, _ in names["brands"][:BRAND_ALIASES])]).strip()


def build_index(documents: list[dict], names: dict[str, dict] | None = None, *,
                class_headings: dict[str, str] | None = None,
                presentation: Callable[[dict, str], dict] | None = None) -> list[dict]:
    names = names or {}
    class_headings = class_headings or {}
    records: list[dict] = []
    for document in documents:
        version = document["version"]
        attachments = {a["ordinal"]: a for a in document["attachments"]}
        for entry in document["entries"]:
            source = attachments[entry["attachment_ordinal"]]
            entry = criterion_text(entry, source)
            source_body = entry.get("source_body", entry["body"])
            class_no = entry["class_no"]
            body = source_body[:MAX_BODY_CHARS] if class_no else source_body
            class_header = entry["class_header"]
            if class_header.strip() == f"[{class_no}]":
                class_header = class_headings.get(class_no, class_header)
            records.append({
                "key": entry["block_identity"],
                "title": entry["title"],
                "body": body,
                **(presentation(entry, body) if presentation is not None else {}),
                "truncated": len(source_body) > len(body),
                "action": entry["action"],
                "class_no": class_no,
                "class_header": class_header,
                "effective_date": version["시행일자"],
                "notice_number": version["발령번호"],
                "sequence": version["행정규칙일련번호"],
                "source_name": source["original_name"],
                "source_sha256": source["sha256"],
                "role": "" if entry["class_no"] else source["role"],
                "ordinal": source["ordinal"],
                **{field: entry[field] for field in SERIES_FIELDS if field in entry},
                **source.get("qa_source", {}),
                **({"source_url": source["source_url"]} if source.get("qa_source", {}).get("has_source_figure") else {}),
                **({"hira_url": source["hira_url"]} if "hira_url" in source else {}),
            })
            if class_no:
                codes = criterion_citations(entry["title"], source_body, version["발령번호"])
                if codes:
                    records[-1]["cited_codes"] = codes
                if entry.get("aliases"):
                    records[-1]["approved_aliases"] = entry["aliases"]
            aliases = entry.get("aliases") or (name_aliases(names.get(entry["block_identity"])) if class_no else "")
            if aliases:
                records[-1]["aliases"] = aliases
    return sorted(records, key=lambda r: (r["key"], r["effective_date"], r["sequence"], r["source_sha256"]))


# Fields the search page reads. Hashes and the other bookkeeping fields stay in the SQLite snapshot.
CRITERIA_INDEX_FIELDS = ("key", "title", "body", "action", "class_no", "class_header", "effective_date", "notice_number",
                         "sequence", "source_name", "coverage_ordinal", "aliases", "hira_url", "table_views", "cited_codes", *SERIES_FIELDS)
DOCUMENT_INDEX_FIELDS = ("title", "body", "role", "ordinal", "effective_date", "notice_number", "sequence",
                         "table_views", "annex_path", "source_page", "attribution", "source_ordinal", "publisher",
                         "has_source_figure", "source_url")


def browser_record(record: dict, fields: tuple[str, ...]) -> dict:
    slim = {field: record[field] for field in fields if field in record}
    if record["truncated"]:
        slim["truncated"] = True
    return slim


def _compact_json(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n"


def document_index_bytes(index: list[dict]) -> bytes:
    return _compact_json([browser_record(row, DOCUMENT_INDEX_FIELDS)
                          for row in index if not row["class_no"]]).encode()


def criteria_index_bytes(index: list[dict], product_codes=()) -> bytes:
    criteria_rows = []
    for row in index:
        if not row["class_no"]:
            continue
        record = browser_record(row, CRITERIA_INDEX_FIELDS)
        codes = published_citations(record.pop("cited_codes", ()), product_codes)
        if codes:
            record["cited_codes"] = codes
        criteria_rows.append(record)
    return _compact_json(criteria_rows).encode()
