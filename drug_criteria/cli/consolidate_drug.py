import argparse
from collections import Counter
from pathlib import Path

from drug_criteria.contracts.paths import LEDGER_SUCCESSIONS
from drug_criteria.infra.common import DATA, today_kst
from drug_criteria.infra.common import validate_credential_fields
from drug_criteria.l1.mohw_drug import (
    SERIES,
    add_portal_baselines,
    attach_predecessors,
    consolidate_notices,
    end_successions,
    flag_reference_gaps,
    link_revisions,
    validate,
    validate_sources,
)
from drug_criteria.parsing.hira_drug import date_ok
from drug_criteria.storage.l1 import read_json, write_jsonl


def main():
    parser = argparse.ArgumentParser(prog="python -m drug_criteria.cli.consolidate_drug", description="약제 기준의 시행일별 개정 이력을 작성합니다")
    parser.add_argument("--output-dir", type=Path, default=DATA / "items")
    parser.add_argument("--portal", type=Path, default=DATA / "hira_portal/drug_items.json")
    parser.add_argument("--as-of", default=today_kst(), help="감사 기준일 (YYYYMMDD)")
    parser.add_argument("--data-dir", type=Path, default=DATA, help="연혁과 정규화 입력 경로")
    args = parser.parse_args()
    if not date_ok(args.as_of):
        parser.error("감사 기준일을 확인하세요.")
    args.output_dir.mkdir(parents=True, exist_ok=True)
    outputs = [args.output_dir / f"{SERIES}{suffix}.jsonl" for suffix in ("", ".unplaced")]
    notices = read_json(args.data_dir / "versions.json")
    source_bodies = {}
    by_id, unplaced = consolidate_notices(
        notices, args.data_dir / "normalized", raw=args.data_dir / "raw", source_bodies=source_bodies,
    )
    items = []
    if args.portal.exists():
        from drug_criteria.l1.drug_evidence import audit_current_references

        items = read_json(args.portal)["items"]
        validate_credential_fields(items)
        attach_predecessors(by_id, items)
        flag_reference_gaps(by_id, audit_current_references(by_id, items, notices), unplaced)
        add_portal_baselines(by_id, unplaced, items, args.as_of, source_bodies=source_bodies)
    records = end_successions(link_revisions(by_id), read_json(LEDGER_SUCCESSIONS),
                              notices, args.data_dir / "normalized")
    validate(records)
    validate_sources(records, notices, args.data_dir / "normalized", items, unplaced)
    validate_credential_fields(unplaced)
    write_jsonl(outputs[0], records)
    write_jsonl(outputs[1], unplaced)
    current = [row for row in records if row["valid_from"] and row["valid_from"] <= args.as_of
               and (row["valid_to"] is None or args.as_of < row["valid_to"])]
    print(f"고시 {len(notices)}건, 항목 {len(by_id)}건, 개정 {len(records)}건, 미배치 {len(unplaced)}건")
    print(dict(Counter(row["action"] for row in records)))
    print(dict(Counter(row["status"] for row in current)))


if __name__ == "__main__":
    main()
