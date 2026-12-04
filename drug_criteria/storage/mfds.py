from __future__ import annotations

from datetime import datetime, timezone

from drug_criteria.infra.common import DATA


ITEMS_DIR = DATA / "mfds" / "items"
CAUTIONS_PATH = DATA / "cautions" / "cautions.jsonl"


def now_utc() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")
