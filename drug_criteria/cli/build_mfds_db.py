import argparse
import sqlite3
from pathlib import Path

from drug_criteria.contracts.mfds_paths import ITEMS_DIR
from drug_criteria.storage.mfds_db import build


def main() -> None:
    parser = argparse.ArgumentParser(prog="python -m drug_criteria.cli.build_mfds_db", description="식약처 허가 품목 SQLite(mfds.db) 생성")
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
