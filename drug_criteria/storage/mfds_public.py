from __future__ import annotations

import json
import re
from pathlib import Path

from drug_criteria.infra.common import validate_mfds_source


EE_MARKUP_LEFTOVER = re.compile(r"<[a-zA-Z/][^>]*>|&[a-zA-Z#][a-zA-Z0-9]*;")

def has_clean_current_text(record: dict) -> bool:
    """Every collected item is published unless its current text still has pre-v3 markup."""
    revisions = record.get("revisions") or []
    if not revisions:
        return False
    return not EE_MARKUP_LEFTOVER.search(str(revisions[0].get("ee_text") or ""))


MFDS_PUBLIC_ITEM_FIELDS = (
    "schema_version", "complete", "item_seq", "item_name", "entp_name", "permit_date",
    "cancel_date", "status", "main_item_ingr", "main_item_ingr_eng", "edi_code", "atc_code",
    "source_url", "history_fetched_at", "class_no",
)
MFDS_PUBLIC_REVISION_FIELDS = (
    "revision_id", "content_sha256", "ee_text", "ee_doc_id", "first_observed_at",
    "last_observed_at", "normalizer_version", "official_revision_date",
)


def iter_mfds_records(items: Path):
    for path in sorted(items.glob("*.json")):
        record = json.loads(path.read_text(encoding="utf-8"))
        if record.get("complete") is not True:
            raise RuntimeError(f"incomplete MFDS item: {path}")
        if has_clean_current_text(record):
            validate_mfds_source(record)
            revisions = record.get("revisions") or []
            published = {field: record[field] for field in MFDS_PUBLIC_ITEM_FIELDS if field in record}
            published["revisions"] = [
                {field: revision[field] for field in MFDS_PUBLIC_REVISION_FIELDS if field in revision}
                for revision in revisions
            ]
            yield path.name, published
