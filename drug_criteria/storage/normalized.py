from __future__ import annotations

import json
from pathlib import Path

from drug_criteria.contracts.criteria_constants import CRITERIA_SCHEMA_VERSION
from drug_criteria.contracts.paths import DATA


NORMALIZED = DATA / "normalized"


def load_normalized(normalized: Path = NORMALIZED) -> list[dict]:
    if not normalized.is_dir():
        return []
    documents = []
    for path in sorted(normalized.glob("*.json")):
        document = json.loads(path.read_text(encoding="utf-8"))
        if (document.get("complete") is not True or document.get("schema_version", CRITERIA_SCHEMA_VERSION) != CRITERIA_SCHEMA_VERSION
                or not isinstance(document.get("version"), dict)
                or not isinstance(document.get("attachments"), list)
                or not isinstance(document.get("entries"), list)):
            raise RuntimeError(f"정규화 문서가 불완전하거나 지원하지 않는 형식입니다: {path}")
        documents.append(document)
    return documents
