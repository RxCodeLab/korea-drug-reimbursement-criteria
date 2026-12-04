import argparse
import json
import re
from datetime import date
from pathlib import Path

from drug_criteria.contracts.paths import BASE, DATA
from drug_criteria.contracts.research_paths import L1_ITEMS
from drug_criteria.infra.common import today_kst
from drug_criteria.search.semantic.build import build_index


def main():
    parser = argparse.ArgumentParser(prog="python -m drug_criteria.cli.embed_items",
                                     description="시행 중인 L1 급여기준 임베딩 색인을 생성합니다.")
    parser.add_argument("--as-of", default=today_kst(), help="기준일 YYYYMMDD")
    parser.add_argument("--input", type=Path, default=L1_ITEMS, help="L1 원장 디렉터리")
    parser.add_argument("--output", type=Path, default=DATA / "embeddings", help="로컬 색인 출력 디렉터리")
    parser.add_argument("--model-dir", type=Path, help="검증할 로컬 모델 디렉터리")
    parser.add_argument("--threads", type=int, default=4, help="추론에 사용할 스레드 수")
    args = parser.parse_args()
    if not re.fullmatch(r"[0-9]{8}", args.as_of) or args.threads < 1:
        parser.error("기준일은 YYYYMMDD이며 스레드 수는 양수여야 합니다.")
    public = (BASE / "public").resolve()
    output = args.output.resolve()
    if output.is_relative_to(public):
        parser.error("색인은 공개 빌드 경로에 쓸 수 없습니다.")
    try:
        date.fromisoformat(args.as_of)
        result = build_index(args.input, output, args.model_dir, args.as_of, args.threads)
    except (ImportError, KeyError, ValueError, OSError) as error:
        parser.error(str(error))
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main()
