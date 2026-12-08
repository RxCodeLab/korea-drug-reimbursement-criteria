import argparse
import os
from pathlib import Path

from drug_criteria.contracts.hira_products import CATALOGUE_BASELINE_COUNT
from drug_criteria.contracts.paths import DATA
from drug_criteria.infra.common import today_kst
from drug_criteria.sources.hira.products import PAGE_SIZE, fetch_products
from drug_criteria.storage.hira_products import store_products


def collect_products(data: Path, key: str, *, page_size: int = PAGE_SIZE, previous_count=0, progress=None):
    rows = fetch_products(key, page_size=page_size, progress=progress)
    return store_products(data, rows, today_kst(), previous_count=previous_count)


def main() -> None:
    parser = argparse.ArgumentParser(description="건강보험심사평가원 약가기준 품목을 수집합니다.")
    parser.add_argument("--data-dir", type=Path, default=DATA, help="약가기준 수집 자료 저장 경로")
    parser.add_argument("--page-size", type=int, default=PAGE_SIZE, help="한 페이지 결과 수")
    args = parser.parse_args()
    if args.page_size < 1:
        parser.error("--page-size는 1 이상이어야 합니다.")
    key = os.environ.get("HIRA_DATA_GO_KEY")
    if not key:
        parser.exit(1, "HIRA_DATA_GO_KEY 환경 변수를 설정해야 합니다.\n")
    try:
        receipt = collect_products(args.data_dir, key, page_size=args.page_size, previous_count=CATALOGUE_BASELINE_COUNT,
                                   progress=lambda count, total: print(f"약가기준 {count:,}/{total:,}행", flush=True))
    except (OSError, RuntimeError, ValueError) as error:
        parser.exit(1, f"{error}\n")
    print(f"약가기준 {receipt['totalCount']:,}행 · 보험코드 {receipt['insurance_codes']:,}개")


if __name__ == "__main__":
    main()
