import argparse
from datetime import date
from pathlib import Path

from drug_criteria.contracts.paths import DATA
from drug_criteria.ontology.build import build
from drug_criteria.ontology.hira_snapshot import snapshot
from drug_criteria.ontology.output import QUERIES, query, sample, save, write_jsonl
from drug_criteria.ontology.schema import canonical


def day(value):
    if len(value) != 8 or not value.isdigit():
        raise argparse.ArgumentTypeError("날짜는 YYYYMMDD로 입력하세요.")
    try:
        date.fromisoformat(value)
    except ValueError as error:
        raise argparse.ArgumentTypeError("유효한 날짜를 입력하세요.") from error
    return value


def main(argv=None):
    parser = argparse.ArgumentParser(prog="python -m drug_criteria.cli.ontology")
    commands = parser.add_subparsers(dest="command", required=True)
    create = commands.add_parser("build", help="내부용 온톨로지 생성")
    create.add_argument("--items", type=Path, default=DATA / "items")
    create.add_argument("--published", type=Path)
    create.add_argument("--mfds", type=Path)
    create.add_argument("--hira", type=Path)
    create.add_argument("--athena", type=Path)
    create.add_argument("--snomed", type=Path)
    create.add_argument("--llm-fallback", type=Path)
    create.add_argument("--output", type=Path, default=DATA / "ontology")
    hira = commands.add_parser("snapshot-hira", help="공식 약제급여목록 보관본에서 CSV 생성")
    hira.add_argument("--archive", type=Path, required=True)
    hira.add_argument("--as-of", type=day, required=True)
    hira.add_argument("--since", type=day, help="이 날짜부터 약제급여목록 이력을 추출합니다.")
    hira.add_argument("--spill", type=Path, required=True)
    hira.add_argument("--output", type=Path, required=True)
    lookup = commands.add_parser("query", help="시행일별 연결 조회")
    lookup.add_argument("kind", choices=QUERIES)
    lookup.add_argument("value")
    lookup.add_argument("--series", default="mohw_drug")
    lookup.add_argument("--as-of", type=day, required=True)
    lookup.add_argument("--database", type=Path, default=DATA / "ontology" / "ontology.sqlite")
    review = commands.add_parser("sample", help="원문 대조용 층화 무작위 표본")
    review.add_argument("--database", type=Path, default=DATA / "ontology" / "ontology.sqlite")
    review.add_argument("--output", type=Path, required=True)
    review.add_argument("--limit", type=int, default=100)
    review.add_argument("--seed", default="20261205")
    args = parser.parse_args(argv)
    if args.command == "build":
        for path in (args.items, args.published, args.mfds, args.hira, args.athena, args.snomed, args.llm_fallback):
            if path is not None and not path.exists():
                parser.error(f"입력 경로가 없습니다: {path}")
        graph, _, summary, unmatched = build(args.items, published=args.published, mfds=args.mfds, hira=args.hira,
                                             athena=args.athena, snomed=args.snomed, fallback=args.llm_fallback)
        save(args.output, graph, summary, unmatched)
        print(canonical(summary))
    elif args.command == "snapshot-hira":
        if args.since and args.since > args.as_of:
            parser.error("이력 시작일은 기준일 이하여야 합니다.")
        snapshot(args.archive, date.fromisoformat(args.as_of).isoformat(), args.output, args.spill,
                 since=date.fromisoformat(args.since).isoformat() if args.since else None)
    elif args.command == "query":
        try:
            rows = query(args.database, args.kind, args.value, args.as_of, args.series)
        except ValueError as error:
            parser.error(str(error))
        print(canonical(rows))
    else:
        if args.limit < 1:
            parser.error("표본 수는 양수여야 합니다.")
        write_jsonl(args.output, sample(args.database, args.limit, args.seed))


if __name__ == "__main__":
    main()
