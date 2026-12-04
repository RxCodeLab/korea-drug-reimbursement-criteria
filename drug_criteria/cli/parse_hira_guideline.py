import argparse
from pathlib import Path

from drug_criteria.contracts.research_paths import L1_ITEMS, HIRA_RAW
from drug_criteria.l1.hira_guideline import run


def main():
    parser = argparse.ArgumentParser(prog="python -m drug_criteria.cli.parse_hira_guideline", description="HIRA 심사지침 항목의 L1 변환")
    parser.add_argument("--raw-dir", type=Path, default=HIRA_RAW)
    parser.add_argument("--output-dir", type=Path, default=L1_ITEMS)
    args = parser.parse_args()
    run(args.raw_dir, args.output_dir)


if __name__ == "__main__":
    main()
