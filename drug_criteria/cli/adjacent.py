import argparse
import json
from pathlib import Path

from drug_criteria.l1.adjacent import consolidate
from drug_criteria.l1.drug_price import SERIES as PRICE_SERIES, consolidate_prices
from drug_criteria.sources.law.adjacent import NOTICES, collect


def main():
    parser = argparse.ArgumentParser(description="복지부 인접 고시 연혁을 수집하고 L1 원장을 만듭니다")
    parser.add_argument("series", choices=NOTICES)
    parser.add_argument("--work", type=Path, required=True, help="원본 첨부 캐시 경로")
    parser.add_argument("--output", type=Path, required=True, help="L1 원장 경로")
    parser.add_argument("--offline", action="store_true", help="기존 첨부 캐시를 사용합니다")
    parser.add_argument("--workers", type=int, choices=range(1, 9), default=4)
    args = parser.parse_args()
    folder = args.work / NOTICES[args.series][0]
    if not args.offline:
        collect(folder, args.series, args.workers)
    stats = (consolidate_prices(folder, args.output, args.workers) if args.series == PRICE_SERIES
             else consolidate(args.series, folder, args.output, args.workers))
    print(json.dumps(stats, ensure_ascii=False))


if __name__ == "__main__":
    main()
