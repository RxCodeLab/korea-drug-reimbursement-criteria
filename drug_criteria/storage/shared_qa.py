from __future__ import annotations

import json
import re
from pathlib import Path

from drug_criteria.infra.common import DATA


def load_records(path: Path = DATA / "shared_qa_blocks.json") -> list[dict]:
    try:
        records = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ValueError(f"공통 질의응답 확정 목록을 읽을 수 없습니다: {path}") from exc
    if not isinstance(records, list):
        raise ValueError(f"공통 질의응답 확정 목록은 배열이어야 합니다: {path}")
    seen = set()
    for number, record in enumerate(records, 1):
        where = f"공통 질의응답 확정 목록 {path}의 {number}번 항목"
        if not isinstance(record, dict):
            raise ValueError(f"{where}은(는) 객체여야 합니다")
        for field in ("notice_number", "owner_title", "heading", "attachment_sha256", "block_sha256"):
            value = record.get(field)
            if not isinstance(value, str) or not value.strip() or len(value.splitlines()) != 1:
                raise ValueError(f"{where}에 올바른 {field} 값이 필요합니다")
            if field.endswith("sha256") and not re.fullmatch(r"[0-9a-f]{64}", value):
                raise ValueError(f"{where}의 {field} 값이 SHA-256 형식에 맞지 않습니다")
        ordinal, titles = record.get("attachment_ordinal"), record.get("recipient_titles")
        if type(ordinal) is not int or ordinal < 1:
            raise ValueError(f"{where}에 올바른 attachment_ordinal 값이 필요합니다")
        if (not isinstance(titles, list) or not titles
                or any(not isinstance(title, str) or not title.strip() for title in titles)
                or len(set(titles)) != len(titles) or record["owner_title"] in titles):
            raise ValueError(f"{where}에 올바른 recipient_titles 값이 필요합니다")
        indices = record.get("table_indices")
        if (not isinstance(indices, list) or any(type(index) is not int or index < 0 for index in indices)
                or len(set(indices)) != len(indices)):
            raise ValueError(f"{where}에 올바른 table_indices 값이 필요합니다")
        attachment = record["notice_number"], ordinal, record["attachment_sha256"]
        keys = {
            ("heading", record["heading"]): "고시·첨부·제목이 같은 확정 기록이 중복되었습니다",
            **{("copy", record["block_sha256"], title): f"같은 블록을 같은 수신 기준에 복사하는 기록이 중복되었습니다 ({title})"
               for title in titles},
            ("owner", record["owner_title"]): "고시·첨부·원본 기준이 같아 확정 블록이 겹칩니다",
        }
        for key, message in keys.items():
            if (*attachment, *key) in seen:
                raise ValueError(f"{where}에서 {message}")
            seen.add((*attachment, *key))
    return records
