import argparse
import json
from pathlib import Path
from subprocess import SubprocessError

from drug_criteria.contracts.coverage_dates import parse_date
from drug_criteria.contracts.ledger import ledger_from_json
from drug_criteria.infra.common import atomic_json, validate_credential_fields
from drug_criteria.l1.copay_exception import exception_on
from drug_criteria.storage.l1 import read_json
from drug_criteria.verify.copay_exception import build_checked_ledger


def main():
    parser = argparse.ArgumentParser(description="본인일부부담금 산정특례 특정기호 원장을 만들고 진료일 기준으로 조회합니다.")
    commands = parser.add_subparsers(dest="command", required=True)
    build = commands.add_parser("build", help="법제처와 보건복지부 게시판의 고시 원문으로 원장을 생성하고 검증합니다.")
    build.add_argument("originals", type=Path, help="법령 본문, 별표와 복지부 게시 첨부를 내려받은 디렉터리")
    build.add_argument("output", type=Path, help="생성할 원장 JSON 경로")
    build.add_argument("--report", type=Path, help="검증 결과 JSON 경로")
    lookup = commands.add_parser("lookup", help="진료일의 산정특례 특정기호를 조회합니다.")
    lookup.add_argument("ledger", type=Path)
    lookup.add_argument("--as-of", required=True, metavar="YYYYMMDD")
    lookup.add_argument("--code")
    lookup.add_argument("--kcd")
    lookup.add_argument("--category")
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
                                  checkpoints=len(report["checkpoints"]),
                                  presence_matched=sum(row["matches"] for row in report["presence"]),
                                  presence=len(report["presence"])), ensure_ascii=False, sort_keys=True))
        else:
            parse_date(args.as_of)
            inputs = read_json(args.ledger)
            validate_credential_fields(inputs)
            ledger = ledger_from_json(**inputs)
            print(json.dumps(exception_on(ledger, args.as_of, code=args.code, kcd=args.kcd, category=args.category),
                             ensure_ascii=False, sort_keys=True))
    except (OSError, ValueError, TypeError, ImportError, SubprocessError) as error:
        parser.exit(1, f"산정특례 원장 처리 실패 ({error})\n")


if __name__ == "__main__":
    main()
