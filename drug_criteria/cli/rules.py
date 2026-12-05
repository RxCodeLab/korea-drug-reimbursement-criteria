import argparse
from pathlib import Path

from drug_criteria.contracts.paths import DATA
from drug_criteria.contracts.research_paths import L1_ITEMS
from drug_criteria.ontology.aliases import mapping_aliases
from drug_criteria.rules.compare import compare
from drug_criteria.rules.evaluate import evaluate, json_output
from drug_criteria.rules.ontology import condition_candidates, resolve_draft
from drug_criteria.sources.law.adjacent import NOTICES
from drug_criteria.storage.rule_audit import audit_tracked
from drug_criteria.storage.rule_review import (
    load_mappings, load_review_aliases, load_revision, load_rule_schema, read_json, split_review_aliases,
)


SERIES = ("mohw_drug", "mohw_benefit", "hira_onc", "hira_guideline", *NOTICES)


def add_source_arguments(parser, *, with_date=True):
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--series", choices=SERIES, help="저장소의 L1 계열")
    group.add_argument("--l1", type=Path, help="L1 JSONL 경로")
    parser.add_argument("--items", type=Path, default=L1_ITEMS, help="--series로 조회할 L1 원장 디렉터리")
    if with_date:
        parser.add_argument("--as-of", help="적용일 YYYYMMDD")


def revision_from_args(args, rule):
    return load_revision(args.l1 or args.items / f"{args.series}.jsonl", rule)


def read_draft_set(directory):
    drafts = {}
    for path in sorted(directory.glob("*.json")):
        rule = read_json(path)
        key = rule["item_id"], rule["revision_id"]
        if key in drafts:
            raise ValueError(f"같은 항목의 초안이 두 개 이상입니다. {path}")
        drafts[key] = rule
    return drafts


def compare_revision(left, right, revision, *, schema, mappings, local_aliases, as_of, ontology=None):
    if ontology is not None:
        candidates = condition_candidates(ontology, revision)
        left, right = resolve_draft(left, candidates), resolve_draft(right, candidates)
    confirmed, proposals = split_review_aliases(local_aliases.get(revision["revision_id"], {}))
    return compare(left, right, revision, schema=schema, aliases=mapping_aliases(mappings, confirmed),
                   proposals=proposals, as_of=as_of)


def compare_pilot(args, schema, mappings, *, ontology=None):
    pilot = read_json(args.review_dir / "pilot_set.json")
    candidates = {(row["item_id"], row["revision_id"]): row for row in pilot["items"]}
    if not candidates or len(pilot["items"]) != len(candidates):
        raise ValueError("파일럿 대상이 비어 있거나 중복되었습니다.")
    left, right = (read_draft_set(args.review_dir / args.round / side) for side in ("sol", "terra"))
    if left.keys() != candidates.keys() or right.keys() != candidates.keys():
        raise ValueError("두 초안 묶음의 항목과 개정본이 파일럿 목록과 일치해야 합니다.")
    local_aliases = load_review_aliases(args.review_dir)
    reports = []
    for key, row in candidates.items():
        series = row["series"]
        if series not in SERIES:
            raise ValueError(f"알 수 없는 L1 계열입니다. {series}")
        revision = load_revision(args.items / f"{series}.jsonl", row)
        reports.append(compare_revision(left[key], right[key], revision, schema=schema, mappings=mappings,
                                        local_aliases=local_aliases, as_of=pilot["as_of"], ontology=ontology))
    return "\n".join(reports)


def main():
    parser = argparse.ArgumentParser(prog="python -m drug_criteria.cli.rules", description="로컬 규칙 검토")
    commands = parser.add_subparsers(dest="command", required=True)
    evaluator = commands.add_parser("evaluate", help="입력 사실로 규칙을 평가합니다.")
    evaluator.add_argument("rule", type=Path)
    evaluator.add_argument("facts", type=Path)
    add_source_arguments(evaluator)
    comparison = commands.add_parser("compare", help="동일 개정본의 초안 두 개를 비교합니다.")
    comparison.add_argument("draft_a", type=Path)
    comparison.add_argument("draft_b", type=Path)
    add_source_arguments(comparison)
    pilot = commands.add_parser("pilot", help="파일럿의 모든 초안 쌍을 비교합니다.")
    pilot.add_argument("--review-dir", type=Path, default=DATA / "rules", help="로컬 초안 및 대상 목록")
    pilot.add_argument("--items", type=Path, default=L1_ITEMS, help="L1 원장 디렉터리")
    pilot.add_argument("--round", choices=("drafts", "drafts_v2"), default="drafts_v2")
    candidates = commands.add_parser("conditions", help="한 개정의 검토용 온톨로지 조건을 표시합니다.")
    candidates.add_argument("item_id")
    candidates.add_argument("revision_id")
    add_source_arguments(candidates, with_date=False)
    for command in (evaluator, comparison, pilot, candidates):
        command.add_argument("--ontology", type=Path, required=command is candidates,
                             help="검토용 온톨로지 SQLite 경로")
    audit = commands.add_parser("audit-tracked", help="추적 파일과 스테이지에서 초안 고유 문자열을 검사합니다.")
    audit.add_argument("--review-dir", type=Path, default=DATA / "rules", help="로컬 초안 및 검토 자료 디렉터리")
    audit.add_argument("--items", type=Path, default=L1_ITEMS, help="출처 대조에 쓰는 L1 원장 디렉터리")
    args = parser.parse_args()
    try:
        if args.command == "audit-tracked":
            drafts, patterns, matches = audit_tracked(args.review_dir, args.items)
            for match in matches:
                print(match)
            print(f"초안 {drafts}개 · 검색 패턴 {patterns}개 · 일치 {len(matches)}건")
            if matches:
                raise SystemExit(1)
            return
        schema = load_rule_schema()
        match args.command:
            case "conditions":
                revision = revision_from_args(args, {"item_id": args.item_id, "revision_id": args.revision_id})
                print(json_output(list(condition_candidates(args.ontology, revision).values()), indent=2))
            case "evaluate":
                rule, facts = read_json(args.rule), read_json(args.facts)
                revision = revision_from_args(args, rule)
                if args.ontology is not None:
                    rule = resolve_draft(rule, condition_candidates(args.ontology, revision))
                print(json_output(evaluate(rule, facts, revision=revision, as_of=args.as_of, schema=schema), indent=2))
            case "compare":
                left, right = read_json(args.draft_a), read_json(args.draft_b)
                revision = revision_from_args(args, left)
                print(compare_revision(left, right, revision, schema=schema, mappings=load_mappings(),
                                       local_aliases=load_review_aliases(), as_of=args.as_of, ontology=args.ontology), end="")
            case "pilot":
                print(compare_pilot(args, schema, load_mappings(), ontology=args.ontology), end="")
    except (KeyError, ValueError, OSError) as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()
