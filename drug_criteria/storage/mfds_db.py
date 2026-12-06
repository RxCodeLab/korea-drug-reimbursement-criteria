from __future__ import annotations

import os
import sqlite3
import tempfile
from pathlib import Path

from drug_criteria.contracts.criteria_constants import EE, UD, mfds_history_complete
from drug_criteria.storage.mfds import CAUTIONS_PATH, ITEMS_DIR, now_utc, MFDS_PRODUCT_COLUMNS, read_mfds_cautions, read_mfds_item
from drug_criteria.storage.mfds_state import MfdsState


SCHEMA = """
CREATE TABLE products(
  item_seq TEXT PRIMARY KEY, item_name TEXT NOT NULL, entp_name TEXT NOT NULL, permit_date TEXT NOT NULL,
  cancel_date TEXT NOT NULL, status TEXT NOT NULL, main_item_ingr TEXT NOT NULL, main_item_ingr_eng TEXT NOT NULL,
  edi_code TEXT NOT NULL, atc_code TEXT NOT NULL, source_url TEXT NOT NULL);
CREATE TABLE indications(
  item_seq TEXT NOT NULL REFERENCES products(item_seq), revision_no INTEGER NOT NULL, text TEXT NOT NULL,
  official_revision_date TEXT, first_observed_at TEXT NOT NULL, last_observed_at TEXT NOT NULL,
  PRIMARY KEY(item_seq, revision_no));
CREATE TABLE usages(
  item_seq TEXT NOT NULL REFERENCES products(item_seq), revision_no INTEGER NOT NULL, text TEXT NOT NULL,
  official_revision_date TEXT, first_observed_at TEXT NOT NULL, last_observed_at TEXT NOT NULL,
  PRIMARY KEY(item_seq, revision_no));
CREATE TABLE cautions(
  item_seq TEXT PRIMARY KEY REFERENCES products(item_seq), text TEXT NOT NULL, observed_at TEXT NOT NULL);
CREATE TABLE build_info(key TEXT PRIMARY KEY, value TEXT NOT NULL);
"""


def build(output: Path, items_dir: Path = ITEMS_DIR, cautions_path: Path = CAUTIONS_PATH,
          *, current_full_verified=False) -> dict[str, int]:
    state = MfdsState(sync_path=items_dir.parent / "sync.json")
    queue = state.load_history_queue()
    history_counts = {
        spec.doc_type: dict.fromkeys(("complete", "pending", "failed", "not_applicable"), 0)
        for spec in (EE, UD)
    }
    with tempfile.NamedTemporaryFile(dir=output.parent, suffix=".tmp", delete=False) as file:
        temporary = Path(file.name)
    counts = dict.fromkeys(("products", "indications", "usages", "cautions"), 0)
    try:
        con = sqlite3.connect(temporary)
        try:
            con.execute("PRAGMA foreign_keys = ON")
            con.executescript(SCHEMA)
            placeholders = ",".join("?" for _ in MFDS_PRODUCT_COLUMNS)
            for path in sorted(items_dir.glob("*.json")):
                try:
                    item = read_mfds_item(path)
                except (OSError, KeyError, TypeError, ValueError) as exc:
                    raise ValueError(f"{path}: {exc}") from None
                con.execute(f"INSERT INTO products VALUES({placeholders})",
                            tuple(item[column] for column in MFDS_PRODUCT_COLUMNS))
                counts["products"] += 1
                for table, spec in (("indications", EE), ("usages", UD)):
                    revisions = item.get(spec.revisions, [])
                    con.executemany(f"INSERT INTO {table} VALUES(?,?,?,?,?,?)", (
                        (item["item_seq"], number, revision[spec.text], revision.get("official_revision_date"),
                         revision["first_observed_at"], revision["last_observed_at"])
                        for number, revision in enumerate(revisions)
                    ))
                    counts[table] += len(revisions)
                    if spec is UD and not revisions:
                        status = "not_applicable"
                    elif mfds_history_complete(item, spec):
                        status = "complete"
                    elif item["item_seq"] in queue[spec.doc_type]["retry_after"]:
                        status = "failed"
                    else:
                        status = "pending"
                    history_counts[spec.doc_type][status] += 1
            if not counts["products"]:
                raise ValueError("식약처 품목 목록이 비어 있습니다")
            listed_at = ""
            for caution in read_mfds_cautions(cautions_path):
                con.execute("INSERT INTO cautions VALUES(?,?,?)",
                            (caution["item_seq"], caution["text"], caution["observed_at"]))
                listed_at = max(listed_at, caution["observed_at"])
            con.execute("DELETE FROM cautions WHERE text = ''")
            counts["cautions"] = con.execute("SELECT COUNT(*) FROM cautions").fetchone()[0]
            con.executemany("INSERT INTO build_info VALUES(?,?)", [
                ("built_at", now_utc()),
                ("cautions_listed_at", listed_at),
                ("current_full_verified", "true" if current_full_verified else "false"),
                ("last_full_run", (state.load_sync() or {}).get("last_full_run") or ""),
                *((f"history_{kind.lower()}_{status}", str(count))
                  for kind, status_counts in history_counts.items() for status, count in status_counts.items()),
                *((f"{table}_rows", str(count)) for table, count in counts.items()),
            ])
            counts["build_info"] = con.execute("SELECT COUNT(*) FROM build_info").fetchone()[0]
            con.commit()
        finally:
            con.close()
        os.replace(temporary, output)
    finally:
        temporary.unlink(missing_ok=True)
    return counts


def release_notes(database: Path) -> str:
    with sqlite3.connect(database) as connection:
        info = dict(connection.execute("SELECT key, value FROM build_info"))
    current = "확인" if info["current_full_verified"] == "true" else "미확인"
    lines = [
        "식약처 의약품 제품 허가정보 SQLite 스냅샷(gzip)입니다.",
        "",
        f"- 현행 품목 전량 열거 검증 여부 · {current}",
        f"- 최근 전량 수집 완료 시각(UTC) · {info['last_full_run'] or '기록 없음'}",
    ]
    for kind, label in (("ee", "효능·효과"), ("ud", "용법·용량")):
        statuses = ", ".join(f"{name} {int(info[f'history_{kind}_{status}']):,}건" for status, name in (
            ("complete", "완료"), ("pending", "대기"), ("failed", "최근 시도 실패"), ("not_applicable", "대상 없음"),
        ))
        lines.append(f"- {label} 이력 · {statuses}")
    return "\n".join(lines) + "\n"
