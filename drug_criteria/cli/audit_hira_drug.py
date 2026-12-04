import argparse
from collections import Counter
from pathlib import Path

from drug_criteria.contracts.paths import DATA
from drug_criteria.infra.common import today_kst
from drug_criteria.infra.common import validate_credential_fields
from drug_criteria.infra.checked_files import write_checked_json
from drug_criteria.l1.drug_evidence import audit_current_references, collect_details, compare_current
from drug_criteria.l1.mohw_drug import consolidate_notices, flag_reference_gaps, link_revisions
from drug_criteria.parsing.hira_drug import date_ok, list_drugs
from drug_criteria.storage.l1 import read_json
from drug_criteria.sources.hira.drug_portal import (
    CachedPortal,
    PAGE_SIZE,
    PORTAL,
    collect_list,
    collect_notice_metadata,
)


def main():
    parser = argparse.ArgumentParser(prog="python -m drug_criteria.cli.audit_hira_drug", description="HIRA 보험인정기준 약제 목록과 상세 페이지를 수집합니다")
    parser.add_argument("--inventory", default=PORTAL / "drug_items.json", type=Path)
    parser.add_argument("--as-of", default=today_kst(), help="감사 기준일 (YYYYMMDD)")
    parser.add_argument("--fetch-notice-dates", action="store_true",
                        help="국가법령정보센터 고시 연혁의 발령일과 시행일을 별도로 수집합니다")
    parser.add_argument("--data-dir", type=Path, default=DATA, help="연혁과 정규화 입력 경로")
    parser.add_argument("--portal-dir", type=Path, default=PORTAL, help="HIRA 약제 캐시 경로")
    parser.add_argument("--output", type=Path, help="감사 결과 경로 (기본값은 --inventory 경로)")
    parser.add_argument("--offline", action="store_true", help="캐시에서만 읽습니다")
    args = parser.parse_args()
    if not date_ok(args.as_of):
        parser.error("감사 기준일을 확인하세요.")
    notice_cache = args.portal_dir / "law_notice_dates.json"
    if args.fetch_notice_dates and not notice_cache.exists():
        if args.offline:
            parser.error("오프라인 실행에 고시 날짜 캐시가 필요합니다")
        collect_notice_metadata(notice_cache)
    portal = CachedPortal(args.portal_dir, offline=args.offline)
    if args.inventory.exists():
        prior = read_json(args.inventory)
        fields = ("id", "mtgHmeDd", "mtgMtrRegSno", "sno", "row", "list_title", "basis", "url")
        drug = [{key: item[key] for key in fields} for item in prior["items"]]
        metadata = {key: prior[key] for key in ("portal_rows", "list_pages", "collected_kst")}
    else:
        rows = collect_list(portal)
        drug = list_drugs(rows)
        metadata = {"portal_rows": len(rows), "list_pages": (len(rows) + PAGE_SIZE - 1) // PAGE_SIZE,
                    "collected_kst": today_kst()}
    validate_credential_fields(drug)
    print(f"목록 {metadata['portal_rows']}행, 약제 표시 {len(drug)}행", flush=True)
    inventory = collect_details(portal, drug, data_root=args.data_dir, notice_cache=notice_cache)
    inventory.update(metadata)
    notices = read_json(args.data_dir / "versions.json")
    local, unplaced = consolidate_notices(notices, args.data_dir / "normalized", raw=args.data_dir / "raw")
    inventory["current_reference_issues"] = audit_current_references(local, inventory["items"], notices)
    flag_reference_gaps(local, inventory["current_reference_issues"], unplaced)
    inventory["comparison"] = compare_current(link_revisions(local), inventory["items"], args.as_of)
    write_checked_json(args.output or args.inventory, inventory)
    print(dict(Counter(item["match"] for item in inventory["items"])), flush=True)


if __name__ == "__main__":
    main()
