import argparse
import sys

from drug_criteria.contracts.research_paths import BENEFIT_LINEAGE, BENEFIT_VERSIONS
from drug_criteria.infra.attachment_refresh import AttachmentRefresh
from drug_criteria.infra.checked_files import write_checked_json
from drug_criteria.sources.law.benefit import (
    fetch_portal, fetch_version, list_versions, previous_benefit_versions, verify_lineage,
)
from drug_criteria.storage.l1 import read_json


def main():
    parser = argparse.ArgumentParser(prog="python -m drug_criteria.cli.fetch_law_benefit", description="국가법령정보센터의 보험급여 고시 연혁과 첨부를 수집합니다")
    parser.add_argument("--seq", action="append", help="지정한 일련번호의 첨부만 수집")
    parser.add_argument("--hira", action="store_true", help="HIRA 비약제 팝업 수집")
    parser.add_argument("--offline", action="store_true", help="캐시에서만 읽습니다")
    args = parser.parse_args()
    if args.hira:
        return fetch_portal(offline=args.offline)
    try:
        if args.offline:
            versions, related = read_json(BENEFIT_VERSIONS), read_json(BENEFIT_LINEAGE)
        else:
            versions, related = list_versions()
            verify_lineage(previous_benefit_versions(BENEFIT_VERSIONS), versions, related)
        selected = set(args.seq or ())
        if selected - {item["행정규칙일련번호"] for item in versions}:
            raise ValueError("보험급여 연혁에 없는 일련번호입니다")
    except (OSError, ValueError, RuntimeError, KeyError, TypeError):
        raise SystemExit("보험급여 연혁을 수집하거나 검증할 수 없습니다") from None
    print(f"보험급여 연혁 {len(versions)}건, 과거 명칭·동명 연혁 후보 {len(related)}건", flush=True)
    refresh = AttachmentRefresh()
    failed = 0
    for item in versions:
        seq = item["행정규칙일련번호"]
        if selected and seq not in selected:
            continue
        try:
            attachments = fetch_version(item, offline=args.offline, refresh=refresh)
            print(f"[완료] {seq} {item['발령번호']} 첨부 {len(attachments)}건", flush=True)
        except (OSError, ValueError, RuntimeError, TypeError):
            failed += 1
            print(f"[실패] {seq} 첨부 수집 또는 검증 실패", file=sys.stderr, flush=True)
    if not args.offline:
        refresh.report("보험급여")
        try:
            refresh.check_limit("보험급여")
        except ValueError as exc:
            raise SystemExit(str(exc)) from None
    if failed:
        raise SystemExit(f"수집 실패 {failed}건")
    if not args.offline:
        write_checked_json(BENEFIT_LINEAGE, related)
        write_checked_json(BENEFIT_VERSIONS, versions)


if __name__ == "__main__":
    main()
