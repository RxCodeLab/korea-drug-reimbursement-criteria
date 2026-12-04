import argparse
from pathlib import Path

from drug_criteria.contracts.paths import BASE, DATA
from drug_criteria.site.semantic.build import build_preview


def main():
    parser = argparse.ArgumentParser(prog="python -m drug_criteria.cli.build_semantic_preview",
                                     description="로컬 시맨틱 검색 미리보기를 조립합니다.")
    parser.add_argument("--output", type=Path, required=True, help="새 미리보기 디렉터리")
    parser.add_argument("--index", type=Path, default=DATA / "embeddings", help="생성한 로컬 색인")
    parser.add_argument("--model-dir", type=Path, required=True, help="고정된 모델과 토크나이저 파일")
    parser.add_argument("--runtime-dir", type=Path, required=True, help="로컬 Transformers.js 3.8.1 dist 경로")
    args = parser.parse_args()
    output = args.output.resolve()
    if args.output.is_symlink() or output.exists() or any(
        output.is_relative_to(path.resolve()) for path in (DATA, BASE / "public")
    ):
        parser.error("미리보기 출력은 data/와 public/ 바깥의 새 디렉터리여야 합니다.")
    try:
        count = build_preview(output, args.index, args.model_dir, args.runtime_dir)
    except (KeyError, ValueError, OSError) as error:
        parser.error(str(error))
    print(f"검색 항목 {count}건 → {output}")


if __name__ == "__main__":
    main()
