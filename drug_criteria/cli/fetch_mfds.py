import argparse

from drug_criteria.infra.common import parse_changes_since
from drug_criteria.sources.mfds.collector import (
    DEFAULT_HISTORY_BACKFILL_LIMIT,
    DEFAULT_INCREMENTAL_WORKERS,
    DEFAULT_PAGE_SIZE,
    DEFAULT_USAGE_HISTORY_BACKFILL_LIMIT,
    collect,
)
from drug_criteria.storage.mfds_state import BACKFILL_PATH, SYNC_PATH, MfdsState


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m drug_criteria.cli.fetch_mfds", description="공공데이터포털 의약품 제품 허가정보 수집")
    parser.add_argument("--max-items", type=int, default=None, help="저장 항목 상한(기본: 제한 없음)")
    parser.add_argument("--page-size", type=int, default=DEFAULT_PAGE_SIZE, help="페이지당 건수")
    parser.add_argument("--incremental-workers", type=int, default=DEFAULT_INCREMENTAL_WORKERS,
                        help="변경분 품목 병렬 처리 수(기본: 8)")
    parser.add_argument("--changes-since",
                        help="지정일(YYYYMMDD)부터 변경분을 다시 조회해 과거 누락을 복구")
    parser.add_argument("--skip-history", action="store_true", help="의약품안전나라 효능·효과 및 용법·용량 변경이력 수집 생략")
    parser.add_argument("--history-backfill-limit", type=int, default=DEFAULT_HISTORY_BACKFILL_LIMIT,
                        help="변경분 처리 뒤 이력이 없는 기존 품목을 이만큼 추가 백필(기본: 200)")
    parser.add_argument("--usage-history-backfill-limit", type=int, default=DEFAULT_USAGE_HISTORY_BACKFILL_LIMIT,
                        help="이력이 없는 품목의 용법·용량 변경이력을 실행당 이만큼 백필(기본: 200)")
    parser.add_argument("--full", action="store_true",
                        help="변경분 대신 전량 열거로 수집(최초 구축·주간 재구축용)")
    args = parser.parse_args(argv)
    for name in ("max-items", "page-size", "incremental-workers", "history-backfill-limit",
                 "usage-history-backfill-limit"):
        value = getattr(args, name.replace("-", "_"))
        if value is not None and value < 1:
            parser.error(f"--{name}은(는) 1 이상이어야 합니다")
    if args.changes_since:
        try:
            parse_changes_since(args.changes_since)
        except ValueError as exc:
            parser.error(str(exc))
    if args.full and args.changes_since:
        parser.error("--full과 --changes-since는 함께 사용할 수 없습니다")
    if args.max_items and args.changes_since:
        parser.error("--max-items와 --changes-since는 함께 사용할 수 없습니다")

    return collect(args, MfdsState(SYNC_PATH, BACKFILL_PATH))


if __name__ == "__main__":
    raise SystemExit(main())
