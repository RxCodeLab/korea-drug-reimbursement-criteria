import argparse
import sqlite3
from pathlib import Path

from drug_criteria.contracts.mfds_paths import ITEMS_DIR
from drug_criteria.storage.mfds_db import build, release_notes


def main() -> None:
    parser = argparse.ArgumentParser(prog="python -m drug_criteria.cli.build_mfds_db", description="식약처 허가 품목 SQLite(mfds.db) 생성")
    parser.add_argument("--output", type=Path, default=Path("mfds.db"))
    parser.add_argument("--data-dir", type=Path, default=ITEMS_DIR.parents[1], help="식약처 입력 자료 디렉터리")
    parser.add_argument("--current-full-verified", action="store_true", help="이번 실행에서 현행 품목 전량 수집을 검증함")
    parser.add_argument("--release-notes", type=Path, help="이력 수록 상태를 기록할 릴리스 설명 파일")
    args = parser.parse_args()
    try:
        counts = build(args.output, args.data_dir / "mfds" / "items",
                       args.data_dir / "cautions" / "cautions.jsonl",
                       current_full_verified=args.current_full_verified)
        if args.release_notes:
            args.release_notes.write_text(release_notes(args.output), encoding="utf-8")
    except (OSError, ValueError, sqlite3.Error) as exc:
        parser.exit(1, f"식약처 SQLite 생성 실패: {exc}\n")
    print("mfds.db: " + ", ".join(f"{table} {count:,}" for table, count in counts.items()))


if __name__ == "__main__":
    main()
