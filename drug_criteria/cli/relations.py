import argparse
from collections import Counter
from hashlib import sha256
import json
from pathlib import Path

from drug_criteria.contracts.onc_titles import title_names
from drug_criteria.contracts.ingredient_keys import ingredient_key
from drug_criteria.contracts.paths import DATA
from drug_criteria.contracts.relations import STATUS_LABELS, load_records
from drug_criteria.l1.drug_evidence import publication_drug_rows
from drug_criteria.ontology.relations import extract, load_ledgers, title_targets
from drug_criteria.verify.relation_publication import (CANDIDATE_REPORT, MANIFEST, TITLE_TARGETS,
                                                       RelationPublicationError, gate, input_digests,
                                                       pinned_failures, publication_manifest)
from drug_criteria.verify.relations import (Sources, context, demote, finalize, repair, sample, settle,
                                            single_regimens, verify)


ROOT = Path(__file__).resolve().parents[2]
LEDGER_CLAIMS = ROOT / "data" / "coverage" / "ledger_successions.json"
REVIEWED_CONFLICTS = ROOT / "data" / "coverage" / "history_conflicts.json"
REGISTRY = ROOT / "data" / "coverage" / "registry.json"


def read_json(path, default=None):
    if default is not None and not path.is_file():
        return default
    return json.loads(path.read_text(encoding="utf-8"))


def write_jsonl(path, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    with temporary.open("w", encoding="utf-8") as stream:
        for row in rows:
            stream.write(json.dumps(row, ensure_ascii=False, sort_keys=True) + "\n")
    temporary.replace(path)


def write_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    temporary.replace(path)


def read_jsonl(path):
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def normalized_documents(data):
    documents = {"mohw_drug": [], "mohw_benefit": []}
    for series, folder in (("mohw_drug", "normalized"), ("mohw_benefit", "normalized_benefit")):
        for path in sorted((data / folder).glob("*.json")):
            documents[series].append(read_json(path))
    return documents


def build(args):
    data = args.data
    sources = Sources(data, root=ROOT)
    provided = None
    if args.publication:
        drug_rows = publication_drug_rows(data, read_json(LEDGER_CLAIMS))
        provided = {"mohw_drug": drug_rows}
    ledgers = load_ledgers(args.items, provided)
    audit = read_json(args.items / "mohw_benefit.audit.json", {})
    drug_popups = read_json(data / "hira_portal" / "drug_items.json", {}).get("items", [])
    wanted = {event["id"] for event in audit.get("portal_reconciliation", ())} | {row["id"] for row in drug_popups}
    popup_files = {}
    for popup_id in sorted(wanted):
        info = sources.popup_file(popup_id)
        if info:
            popup_files[popup_id] = {"artifact": info["artifact"], "sha256": info["sha256"]}
    groups = {ingredient_key(name) for name in title_names()[2]}
    digests = {key: value[1] for key, value in sources.attachments.items()}
    relations, pending, counts, index = extract(
        ledgers, registry=read_json(REGISTRY), normalized=normalized_documents(data),
        claims=read_json(LEDGER_CLAIMS), conflicts=read_json(REVIEWED_CONFLICTS), audit=audit,
        drug_popups=drug_popups, popup_files=popup_files, groups=groups,
        decision_files={name: {"path": str(path.relative_to(ROOT)), "sha256": sha256(path.read_bytes()).hexdigest()}
                        for name, path in (("ledger", LEDGER_CLAIMS), ("conflicts", REVIEWED_CONFLICTS))},
        digests=digests)
    settled, settle_counts = settle(pending, sources)
    relations = finalize(load_records(relations + settled))
    first, first_totals = verify(relations, index.rows, sources)
    relations, repair_counts = repair(relations, first, sources)
    single_before = sum(1 for record in relations if record["method"] == "regimen_title"
                        and record["kind"] == "parent_of" and record["attributes"].get("regimen_components") == 1)
    relations, single_counts = single_regimens(relations, sources)
    relations = finalize(load_records(relations))
    report, totals = verify(relations, index.rows, sources)
    relations, demoted = demote(relations, report)
    relations = finalize(load_records(relations))
    statuses = {record["id"]: record["review"]["status"] for record in relations}
    for row in report:
        row["status"] = statuses[row["id"]]
    summary = {
        "relations": len(relations),
        "verification_before_repair": {"/".join(key): value for key, value in sorted(first_totals.items())},
        "evidence_repairs": {"/".join(key): value for key, value in sorted(repair_counts.items())},
        "single_drug_regimens": {"before": single_before, **single_counts},
        "verification_failed": demoted,
        "by_kind_series_status": tally(relations),
        "extraction": {"/".join(key): value for key, value in sorted(counts.items())},
        "republish_settlement": {"/".join(map(str, key)) if isinstance(key, tuple) else key: value
                                 for key, value in sorted(settle_counts.items(), key=str)},
        "verification": {"/".join(key): value for key, value in sorted(totals.items())},
        "verification_failures": Counter(problem for row in report if not row["ok"]
                                         for problem in [*row["interval_problems"],
                                                         *(check["reason"] for check in row["evidence"]
                                                           if not check["ok"])]),
        "ledger_findings": [{"id": row["id"], "findings": row["ledger_findings"]} for row in report
                            if row["ledger_findings"]],
    }
    write_jsonl(args.output / "relations.jsonl", relations)
    write_jsonl(args.output / "verification.jsonl", report)
    write_json(args.output / "summary.json", summary)
    print(json.dumps({"relations": len(relations), "verified_ok": sum(row["ok"] for row in report),
                      "verified": len(report), "verification_failed": demoted}, ensure_ascii=False))
    if not args.publication:
        return 1 if demoted else 0
    baselines = read_json(data / "hira_drug_baselines.json", [])
    targets = title_targets(baselines)
    write_json(args.output / TITLE_TARGETS, targets)
    candidates, _ = verify([record for record in relations if record["kind"] == "candidate"], index.rows, sources,
                           kinds_status={"candidate"})
    write_jsonl(args.output / CANDIDATE_REPORT, candidates)
    write_json(args.output / MANIFEST, publication_manifest(input_digests(data, drug_rows), report, relations,
                                                            targets, candidates))
    try:
        gate(report, pinned_failures())
    except RelationPublicationError as error:
        print(error)
        return 1
    return 0


def tally(relations):
    table = Counter()
    for record in relations:
        series = record["subject"].get("series") or record["target"].get("series") or "-"
        table[f"{record['kind']}/{series}/{STATUS_LABELS[record['review']['status']]}"] += 1
    return dict(sorted(table.items()))


def review_sheet(args):
    relations = load_records(read_jsonl(args.relations))
    sources = Sources(args.data, root=ROOT)
    rows = []
    chosen = [record for record in relations if not args.kinds or record["kind"] in args.kinds]
    for members in sample(chosen, args.seed, args.limit, args.total, args.by).values():
        for record in members:
            rows.append({"id": record["id"], "kind": record["kind"], "method": record["method"],
                         "subject": record["subject"], "target": record["target"],
                         "attributes": record["attributes"], "interval": record["interval"],
                         "evidence": [{"role": item["role"], "notice_no": item.get("notice_no"),
                                       "quote": item.get("quote"), "context": context(sources, item)}
                                      for item in record["evidence"]]})
    write_jsonl(args.output, rows)
    print(json.dumps({"sampled": len(rows)}, ensure_ascii=False))


def score(args):
    verdicts = read_jsonl(args.verdicts)
    relations = {record["id"]: record for record in read_jsonl(args.relations)}
    table = Counter()
    for verdict in verdicts:
        if verdict.get("verdict") not in {True, False} or not verdict.get("reason"):
            raise SystemExit("판정마다 참·거짓과 사유가 필요합니다.")
        record = relations[verdict["id"]]
        table[record["kind"], record["method"], verdict["verdict"]] += 1
    result = {}
    for (kind, method, verdict), value in sorted(table.items()):
        entry = result.setdefault(kind, {}).setdefault(method, {"true": 0, "false": 0})
        entry["true" if verdict else "false"] += value
    print(json.dumps(result, ensure_ascii=False, indent=1))


def main(argv=None):
    parser = argparse.ArgumentParser(prog="python -m drug_criteria.cli.relations")
    commands = parser.add_subparsers(dest="command", required=True)
    create = commands.add_parser("build", help="관계 계층 추출과 원문 근거 검증")
    create.add_argument("--data", type=Path, default=DATA)
    create.add_argument("--items", type=Path)
    create.add_argument("--output", type=Path, default=DATA / "relations")
    create.add_argument("--publication", action="store_true",
                        help="게시 빌드용: 약제 원장을 게시 입력에서 다시 만들고, 고정한 검증 실패만 허용")
    review = commands.add_parser("sample", help="확정 관계 종류별 무작위 원문 대조 표본")
    review.add_argument("--data", type=Path, default=DATA)
    review.add_argument("--relations", type=Path, required=True)
    review.add_argument("--output", type=Path, required=True)
    review.add_argument("--limit", type=int, default=50)
    review.add_argument("--seed", default="20261208")
    review.add_argument("--kinds", nargs="*", default=[])
    review.add_argument("--total", type=int, help="종류마다 고르게 나눈 전체 표본 수")
    review.add_argument("--by", choices=("kind", "method", "target"), default="kind",
                        help="표본을 나누는 층: 관계 종류, 종류별 추출 방법, 종류별 대상(행위 코드·성분)")
    tally_parser = commands.add_parser("score", help="표본 판정 집계")
    tally_parser.add_argument("--relations", type=Path, required=True)
    tally_parser.add_argument("--verdicts", type=Path, required=True)
    args = parser.parse_args(argv)
    if args.command == "build":
        args.items = args.items or args.data / "items"
        if args.output.resolve() == args.data.resolve() or not args.items.is_dir():
            parser.error("L1 원장 디렉터리와 출력 위치를 확인하세요.")
        return build(args)
    elif args.command == "sample":
        if args.limit < 1:
            parser.error("표본 수는 양수여야 합니다.")
        review_sheet(args)
    else:
        score(args)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
