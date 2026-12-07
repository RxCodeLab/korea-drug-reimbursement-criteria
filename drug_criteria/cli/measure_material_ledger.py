import argparse
import json
from pathlib import Path

from drug_criteria.contracts.ledger import ledger_from_json
from drug_criteria.infra.common import atomic_json
from drug_criteria.verify.material_measurements import measure


def main():
    parser = argparse.ArgumentParser(description="치료재료 원장 대조와 예상 전송량을 집계합니다.")
    parser.add_argument("originals", type=Path)
    parser.add_argument("ledger", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--reference-date", required=True, metavar="YYYYMMDD")
    args = parser.parse_args()
    try:
        data = json.loads(args.ledger.read_text(encoding="utf-8"))
        result = measure(args.originals, ledger_from_json(**data), args.reference_date)
        atomic_json(args.output, result)
    except (OSError, ValueError) as error:
        parser.exit(1, f"치료재료 실측 실패 ({error})\n")


if __name__ == "__main__":
    main()
