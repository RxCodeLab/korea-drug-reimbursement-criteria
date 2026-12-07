import argparse
import json
from pathlib import Path
from subprocess import SubprocessError

from drug_criteria.contracts.coverage_dates import parse_date
from drug_criteria.contracts.ledger import ledger_from_json
from drug_criteria.infra.common import atomic_json, validate_credential_fields
from drug_criteria.l1.selective_benefit import selective_benefit_on
from drug_criteria.storage.l1 import read_json
from drug_criteria.verify.selective_benefit import build_checked_ledger


def main():
    parser = argparse.ArgumentParser(description="선별급여 목록 원장을 만들고 진료일 기준으로 조회합니다.")
    commands = parser.add_subparsers(dest="command", required=True)
    build = commands.add_parser("build", help="고시 별표와 첨부 원문으로 원장을 생성하고 검증합니다.")
    build.add_argument("originals", type=Path, help="고시 별표와 첨부를 내려받은 디렉터리")
    build.add_argument("output", type=Path, help="생성할 원장 JSON 경로")
    build.add_argument("--report", type=Path, help="검증 결과 JSON 경로")
    lookup = commands.add_parser("lookup", help="진료일의 선별급여 목록 등재 상태를 조회합니다.")
    lookup.add_argument("ledger", type=Path)
    lookup.add_argument("--as-of", required=True, metavar="YYYYMMDD")
    lookup.add_argument("--code", required=True, help="행위 분류번호 또는 치료재료 중분류코드")
    args = parser.parse_args()
    try:
        if args.command == "build":
            if args.report and args.report.resolve() == args.output.resolve():
                raise ValueError("원장과 검증 결과 경로가 같습니다.")
            data, report = build_checked_ledger(args.originals)
            validate_credential_fields(data)
            validate_credential_fields(report)
            atomic_json(args.output, data)
            if args.report:
                atomic_json(args.report, report)
            print(json.dumps(dict(editions=len(report["editions"]), events=report["events"],
                                  covered_from=report["covered_from"], covered_until=report["covered_until"],
                                  checkpoints_matched=sum(row["matches"] for row in report["checkpoints"]),
                                  checkpoints=len(report["checkpoints"])), ensure_ascii=False, sort_keys=True))
        else:
            parse_date(args.as_of)
            inputs = read_json(args.ledger)
            validate_credential_fields(inputs)
            ledger = ledger_from_json(**inputs)
            print(json.dumps(selective_benefit_on(ledger, args.as_of, args.code), ensure_ascii=False, sort_keys=True))
    except (OSError, ValueError, TypeError, ImportError, SubprocessError) as error:
        parser.exit(1, f"선별급여 원장 처리 실패 ({error})\n")


if __name__ == "__main__":
    main()
