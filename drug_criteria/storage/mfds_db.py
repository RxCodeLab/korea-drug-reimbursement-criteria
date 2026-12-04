from __future__ import annotations

import argparse
import os
import sqlite3
import tempfile
from pathlib import Path

from drug_criteria.contracts.criteria_constants import EE, UD
from drug_criteria.storage.mfds import CAUTIONS_PATH, ITEMS_DIR, now_utc
from drug_criteria.verify.mfds import MFDS_PRODUCT_COLUMNS, read_mfds_cautions, read_mfds_item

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


def build(output: Path, items_dir: Path = ITEMS_DIR, cautions_path: Path = CAUTIONS_PATH) -> dict[str, int]:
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


def main() -> None:
    parser = argparse.ArgumentParser(description="식약처 허가 품목 SQLite(mfds.db) 생성")
    parser.add_argument("--output", type=Path, default=Path("mfds.db"))
    parser.add_argument("--data-dir", type=Path, default=ITEMS_DIR.parents[1], help="식약처 입력 자료 디렉터리")
    args = parser.parse_args()
    try:
        counts = build(args.output, args.data_dir / "mfds" / "items",
                       args.data_dir / "cautions" / "cautions.jsonl")
    except (OSError, ValueError, sqlite3.Error) as exc:
        parser.exit(1, f"식약처 SQLite 생성 실패: {exc}\n")
    print("mfds.db: " + ", ".join(f"{table} {count:,}" for table, count in counts.items()))


if __name__ == "__main__":
    main()
