import argparse
import sys
from pathlib import Path

from drug_criteria.verify.site_links import TARGETS_PREFIX, bare_regimen_rows, check_links, is_html


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(
        prog="python -m drug_criteria.cli.check_site_links",
        description="빌드된 사이트의 targets/ 페이지 내부 링크와 앵커를 확인합니다",
    )
    parser.add_argument("site_root", type=Path, help="빌드된 사이트 디렉터리")
    args = parser.parse_args(argv)
    root = args.site_root
    if not root.is_dir():
        raise SystemExit(f"[오류] 사이트 디렉터리가 없습니다: {root}")
    files = frozenset(path.relative_to(root).as_posix() for path in root.rglob("*") if path.is_file())
    pages = {
        path: (root / path).read_text(encoding="utf-8")
        for path in sorted(files) if path.startswith(TARGETS_PREFIX) and is_html(path)
    }
    if not pages:
        raise SystemExit(f"[오류] {root / TARGETS_PREFIX}에 HTML 페이지가 없습니다")
    report = check_links(pages, files, lambda path: (root / path).read_text(encoding="utf-8"))
    if report.problems:
        for problem in report.problems:
            print(f"[오류] {problem.message()}", file=sys.stderr)
        raise SystemExit(f"깨진 내부 링크 {len(report.problems)}건 (페이지 {report.pages}개, 내부 링크 {report.links}개 확인)")
    bare = bare_regimen_rows(pages)
    if bare:
        for path, count in sorted(bare.items()):
            print(f"[오류] 제목이 \"항암요법\"뿐인 요법 행 {count}개: {path}", file=sys.stderr)
        raise SystemExit(f"요법 이름 없는 관계 행 {sum(bare.values())}개 (페이지 {len(bare)}개)")
    print(f"targets/ 페이지 {report.pages}개의 내부 링크 {report.links}개를 확인했습니다 (요법 이름 없는 행 0개)")


if __name__ == "__main__":
    main()
