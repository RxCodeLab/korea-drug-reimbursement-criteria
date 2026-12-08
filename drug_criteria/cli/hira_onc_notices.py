import argparse
import json
from datetime import date, timedelta
from pathlib import Path

from drug_criteria.contracts.coverage_dates import member_state, parse_date
from drug_criteria.contracts.paths import DATA
from drug_criteria.contracts.research_paths import HIRA_RAW, L1_ITEMS
from drug_criteria.infra.common import atomic_json, today_kst, validate_credential_fields
from drug_criteria.l1.hira_onc_notices import build
from drug_criteria.verify.onc_notices import PRIMARY_KINDS, notice_history
from drug_criteria.parsing.documents import ExtractionError


LEDGER = DATA / "ledgers" / "hira_onc_notices.json"


def next_day(value):
    return (date.fromisoformat(f"{value[:4]}-{value[4:6]}-{value[6:]}") + timedelta(days=1)).strftime("%Y%m%d")


STATUSES = {"시행 중": "active", "종료": "ended", "시행 전": "before"}


def lookup_entry(entry, as_of):
    proof = [{"checked_through": entry["checked_through"]}] if entry["checked_through"] else []
    if entry.get("deleted_only"):
        member = {"kind": "deletion", "valid_from": entry["valid_to"], "valid_to": None, "unverified_from": None,
                  "proof": proof}
    else:
        member = {"kind": "operative", "valid_from": entry["valid_from"], "valid_to": entry["valid_to"],
                  "unverified_from": None, "proof": proof, "earlier_unknown": entry["earlier_unknown"],
                  "intervals": entry["intervals"]}
    state = member_state(member, as_of)
    steps = [step for step in entry["history"] if step["kind"] in PRIMARY_KINDS | {"삭제"}]
    passed = [step for step in steps if step["effective_date"] <= as_of]
    step = passed[-1] if passed else steps[0] if steps else None
    notice, url = (step["notice"], step["url"]) if step else (entry["notice"], entry["url"])
    return {"status": STATUSES.get(state, "해당일 확인 불가"), "checked_through": entry["checked_through"],
            "valid_from": entry["valid_from"], "valid_to": entry["valid_to"], "notice": notice, "url": url}


def main():
    parser = argparse.ArgumentParser(prog="python -m drug_criteria.cli.hira_onc_notices",
                                     description="심평원 항암요법 공고 원문으로 요법별 시행 공고 원장을 만들고 조회합니다.")
    commands = parser.add_subparsers(dest="command", required=True)
    make = commands.add_parser("build", help="해시를 확인한 공고 첨부와 항암요법 L1 원장으로 공고 원장을 생성합니다.")
    make.add_argument("--raw-dir", type=Path, default=HIRA_RAW)
    make.add_argument("--items", type=Path, default=L1_ITEMS / "hira_onc.jsonl")
    make.add_argument("--output", type=Path, default=LEDGER)
    make.add_argument("--report", type=Path)
    make.add_argument("--covered-until", metavar="YYYYMMDD", help="확인 구간의 제외 끝 날짜 (기본값: 오늘 다음 날)")
    lookup = commands.add_parser("lookup", help="진료일 기준으로 요법의 시행 공고를 조회합니다.")
    lookup.add_argument("item_id")
    lookup.add_argument("--ledger", type=Path, default=LEDGER)
    lookup.add_argument("--as-of", required=True, metavar="YYYYMMDD")
    lookup.add_argument("--data", type=Path, default=DATA, help="수집 성공일·L1 대사 기록·게시판 목록이 있는 자료 폴더")
    args = parser.parse_args()
    try:
        if args.command == "build":
            covered_until = args.covered_until or next_day(today_kst())
            parse_date(covered_until)
            if args.report and args.report.resolve() == args.output.resolve():
                raise ValueError("원장과 검증 결과 경로가 같습니다.")
            ledger, report = build(args.raw_dir, args.items, as_of=covered_until)
            validate_credential_fields(ledger)
            atomic_json(args.output, ledger)
            if args.report:
                atomic_json(args.report, report)
            print(json.dumps({"editions": len(ledger["editions"]),
                              "events": sum(len(edition["events"]) for edition in ledger["editions"]),
                              **report["counts"]}, ensure_ascii=False, sort_keys=True))
        else:
            parse_date(args.as_of)
            current = notice_history(args.data, None, "99991231", args.ledger) or {}
            entry = current.get(args.item_id)
            print(json.dumps([lookup_entry(entry, args.as_of)] if entry else [{"status": "해당일 확인 불가"}],
                             ensure_ascii=False, sort_keys=True))
    except (OSError, ValueError, TypeError, KeyError, ExtractionError) as error:
        parser.exit(1, f"항암요법 공고 원장 처리 실패 ({error})\n")


if __name__ == "__main__":
    main()
