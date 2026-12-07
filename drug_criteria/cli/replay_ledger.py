import argparse
from dataclasses import asdict
import json
from pathlib import Path
from subprocess import SubprocessError

from drug_criteria.contracts.coverage_dates import parse_date
from drug_criteria.contracts.ledger import SCHEMA_VERSION, ledger_from_json
from drug_criteria.infra.common import atomic_json, validate_credential_fields
from drug_criteria.storage.l1 import read_json
from drug_criteria.verify.audit_output import private_audit_path


def code_state(ledger, code, day):
    statuses = ledger.code_states(code, day)
    if not statuses:
        return "해당일 확인 불가"
    if len(statuses) > 1:
        return "범위별 상이"
    return {"active": "시행 중", "suspended": "급여중지", "ended": "종료",
            "before_start": "시행 전"}[next(iter(statuses))]


def main():
    parser = argparse.ArgumentParser(description="코드·수가·본인부담 원장 조회")
    parser.add_argument("ledger", type=Path)
    parser.add_argument("--as-of", required=True, metavar="YYYYMMDD")
    parser.add_argument("--code")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--count", action="store_true")
    mode.add_argument("--state", action="store_true", help="코드의 진료일 상태만 표시")
    parser.add_argument("--private-output", type=Path, help="상세 결과를 Git 제외 감사 경로에 저장")
    args = parser.parse_args()
    if args.state and (not args.code or args.private_output is None):
        parser.error("--state에는 --code와 --private-output이 필요합니다.")
    if args.count and args.private_output is not None:
        parser.error("--count와 --private-output은 함께 사용할 수 없습니다.")

    try:
        output = private_audit_path(args.private_output) if args.private_output is not None else None
        if output is not None and output.resolve() == args.ledger.resolve():
            raise ValueError("원장과 상세 결과 경로가 같습니다.")
        inputs = read_json(args.ledger)
        validate_credential_fields(inputs)
        ledger = ledger_from_json(**inputs)
        parse_date(args.as_of)
        if args.state:
            atomic_json(output, {"code": args.code, "as_of": args.as_of,
                                 "state": code_state(ledger, args.code, args.as_of)})
        else:
            segments = tuple(segment for segment in ledger.replay(args.as_of)
                             if args.code is None or segment.key.identity.value == args.code)
            summary = {"count": len(segments)}
            if output is not None:
                atomic_json(output, {**summary, "schema_version": SCHEMA_VERSION, "feed_id": ledger.feed_id,
                                    "as_of": args.as_of, "editions": [
                                        {key: value for key, value in vars(edition).items()
                                         if key not in {"attachments", "events"}} for edition in ledger.editions],
                                    "segments": [asdict(segment) for segment in segments]})
            print(json.dumps(summary))
    except (OSError, ValueError, TypeError, SubprocessError) as error:
        parser.exit(1, f"원장 조회 실패 ({type(error).__name__})\n")


if __name__ == "__main__":
    main()
