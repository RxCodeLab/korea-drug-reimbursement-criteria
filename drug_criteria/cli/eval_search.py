import argparse
import json
from pathlib import Path

from drug_criteria.search.evaluation import evaluate_site


def main(*, adapter_factory=None, peer_factory=None):
    parser = argparse.ArgumentParser(prog="python -m drug_criteria.cli.eval_search", description="고정 게시 입력의 통합 검색 평가 질의를 실행합니다.")
    parser.add_argument("--site", "--data-dir", type=Path, required=True, help="게시 색인 디렉터리")
    parser.add_argument("--queries", type=Path, default=Path("eval/queries_v1.jsonl"), help="평가 질의 JSONL")
    parser.add_argument("--care-date", metavar="YYYYMMDD", help="이 진료일로 등록된 질의만 평가")
    parser.add_argument("--manifest", type=Path, help="동일 빌드의 출시 멤버 매니페스트")
    parser.add_argument("--manifest-sha256", help="검토한 출시 매니페스트 해시")
    args = parser.parse_args()
    try:
        report = evaluate_site(args.site, args.queries, args.care_date, args.manifest, args.manifest_sha256,
                               adapter_factory=adapter_factory, peer_factory=peer_factory)
    except (OSError, ValueError, KeyError, TypeError, ImportError, AttributeError) as exc:
        parser.exit(2, f"평가 입력을 읽을 수 없습니다 ({type(exc).__name__}).\n")
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
