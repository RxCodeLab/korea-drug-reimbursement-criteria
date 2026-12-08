import argparse
from pathlib import Path

from drug_criteria.contracts.paths import DATA, LEDGER_SUCCESSIONS
from drug_criteria.contracts.research_paths import L1_ITEMS, BENEFIT_NORMALIZED, BENEFIT_VERSIONS
from drug_criteria.sources.law.benefit import PORTAL_CACHE
from drug_criteria.l1.benefit_audit import run
from drug_criteria.storage.l1 import read_json


def main():
    parser = argparse.ArgumentParser(prog="python -m drug_criteria.cli.consolidate_benefit",
                                     description="보험급여 변경의 시행일별 이력과 감사 결과를 작성합니다")
    parser.add_argument("--normalized-dir", type=Path, default=BENEFIT_NORMALIZED, help="정규화 입력 경로")
    parser.add_argument("--output-dir", type=Path, default=L1_ITEMS, help="L1 출력 경로")
    parser.add_argument("--versions", type=Path, default=BENEFIT_VERSIONS, help="보험급여 연혁 경로")
    parser.add_argument("--portal-cache", type=Path, default=PORTAL_CACHE, help="HIRA 비약제 팝업 캐시 경로")
    parser.add_argument("--run1", type=Path, default=DATA / "items_run1/mohw_benefit.jsonl",
                        help="1차 이력 비교에 쓸 JSONL 경로")
    parser.add_argument("--successions", type=Path, default=LEDGER_SUCCESSIONS,
                        help="검토한 항목 승계 목록 경로")
    args = parser.parse_args()
    run(args.versions, args.normalized_dir, args.portal_cache, args.run1, args.output_dir,
        read_json(args.successions))


if __name__ == "__main__":
    main()
