import argparse
from pathlib import Path

from drug_criteria.infra.common import atomic_json
from drug_criteria.verify.material_bridges import build_bridges


def main():
    parser = argparse.ArgumentParser(description="복지부 전체판과 증분 별지의 연결 차이를 집계합니다.")
    parser.add_argument("full_originals", type=Path)
    parser.add_argument("annexes", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    try:
        atomic_json(args.output, build_bridges(args.full_originals, args.annexes))
    except (OSError, ValueError, KeyError) as error:
        parser.exit(1, f"증분 대조 실패 ({type(error).__name__})\n")


if __name__ == "__main__":
    main()
