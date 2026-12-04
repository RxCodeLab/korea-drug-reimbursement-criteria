from __future__ import annotations

import json
from contextlib import closing
from pathlib import Path

from drug_criteria.infra.common import file_sha256


class IngestedWrapsError(RuntimeError):
    def __init__(self):
        super().__init__("검색 DB의 줄바꿈 판정을 확인할 수 없습니다. `python ingest.py`를 실행한 뒤 다시 시도하세요.")



def database_snapshot(database: Path) -> str | None:
    try:
        return file_sha256(database)
    except OSError:
        return None



def with_ingested_wraps(documents: list[dict], database: Path) -> list[dict]:
    import sqlite3

    try:
        with closing(sqlite3.connect(f"{database.resolve().as_uri()}?mode=ro", uri=True)) as con:
            columns = {column[1] for column in con.execute("PRAGMA table_info(entries)")}
            if "criterion_wraps" not in columns:
                raise IngestedWrapsError()
            rows = con.execute("""
                SELECT v.일련번호, a.ordinal, e.block_identity, e.action, e.row_ordinal, e.criterion_wraps
                FROM entries e JOIN versions v USING (ver_id) JOIN attachments a USING (attachment_id)
            """)
            wraps = {tuple(key): dict(json.loads(value)) for *key, value in rows}
        return [
            {**document, "entries": [
                {**entry, "criterion_wraps": wraps[
                    document["version"]["행정규칙일련번호"], entry["attachment_ordinal"],
                    entry["block_identity"], entry["action"], entry.get("row_ordinal", 1)
                ]}
                for entry in document["entries"]
            ]}
            for document in documents
        ]
    except (sqlite3.Error, KeyError, TypeError, ValueError) as error:
        raise IngestedWrapsError() from error
