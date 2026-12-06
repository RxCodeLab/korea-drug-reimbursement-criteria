import argparse
import sys

from drug_criteria.contracts.paths import DATA
from drug_criteria.contracts.publication import PublicationRecords, hira_document
from drug_criteria.contracts.site_series import SERIES_LABELS
from drug_criteria.site.urls import page_slugs
from drug_criteria.verify.coverage import assemble_coverage
from drug_criteria.verify.series import load_series

from drug_criteria.verify.runner import validate


def main() -> None:
    parser = argparse.ArgumentParser(description="게시 자료를 검증합니다")
    parser.add_argument("--require-series", action="store_true", help="보험급여·항암요법·심사지침 원장 필수")
    args = parser.parse_args()
    warnings: list[str] = []
    infos: list[str] = []
    series_documents, notes, errors = [], {}, []
    for series, label in SERIES_LABELS.items():
        if not args.require_series and not (DATA / "items" / f"{series}.jsonl").exists():
            continue
        try:
            documents, note = load_series(DATA, series)
            series_documents.extend(documents)
            notes[series] = note
            infos.append(f"{label} 개정 {note['revisions']}건 · 미배치 {note['unplaced']}건 · "
                         f"미분류 {note['unclassified']}건 · 종료일 미확인 {note['end_unknown']}건 · "
                         f"검토 전용 {note.get('review_only', 0)}건 · 책자 미배치 {note.get('book_unplaced', 0)}건")
        except (OSError, ValueError, TypeError, KeyError) as error:
            errors.append(f"{label} 검증 실패 ({error})")
    def check_coverage(documents, hira_rows):
        try:
            publication = PublicationRecords(documents, [hira_document(row) for row in hira_rows])
            assemble_coverage(publication, series_documents, notes, page_slugs)
        except (OSError, ValueError, TypeError, KeyError) as error:
            errors.append(f"수록 범위 검증 실패 ({error})")

    errors.extend(validate(outline_warnings=warnings, outline_infos=infos, publication_check=check_coverage))
    for info in infos:
        print(f"[정보] {info}")
    for warning in warnings:
        print(f"[경고] {warning}", file=sys.stderr)
    if errors:
        for error in errors:
            print(f"[오류] {error}", file=sys.stderr)
        raise SystemExit(f"검증에서 오류 {len(errors)}건이 발생했습니다")
    print("검증을 통과했습니다")


if __name__ == "__main__":
    main()
