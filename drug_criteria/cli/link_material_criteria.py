import argparse
from pathlib import Path
from subprocess import SubprocessError

from drug_criteria.infra.common import atomic_json
from drug_criteria.parsing.documents import ExtractionError
from drug_criteria.site.criterion import criterion_catalog, criterion_history
from drug_criteria.site.data import criteria_groups
from drug_criteria.verify.audit_output import private_audit_path
from drug_criteria.verify.material_relations import build
from drug_criteria.verify.series import series_document


def archived_history_paths(rows):
    documents = [series_document(row, "mohw_benefit") for row in rows]
    groups = criteria_groups(documents)
    return criterion_history(groups, criterion_catalog(groups, {}))[1]


def main():
    parser = argparse.ArgumentParser(description="치료재료 급여기준의 코드 언급과 코일 승계 근거를 생성합니다.")
    parser.add_argument("items", type=Path)
    parser.add_argument("originals", type=Path)
    parser.add_argument("lineage", type=Path)
    parser.add_argument("--raw-benefit", type=Path, required=True)
    parser.add_argument("output", type=Path)
    parser.add_argument("--audit-output", type=Path, required=True, help="Git에서 제외되는 data/raw/ 아래 검토 경로")
    parser.add_argument("--window-summary", type=Path, help="검토한 과거 원장 전체에서 교차 기간을 집계할 경로")
    args = parser.parse_args()
    try:
        private = private_audit_path(args.audit_output)
        outputs = [private, args.output, *([args.window_summary] if args.window_summary else [])]
        if len(set(path.resolve() for path in outputs)) != len(outputs):
            raise ValueError("보고서와 비공개 검토 경로가 같습니다.")
        triage = []
        window_summary = {} if args.window_summary else None
        report = build(args.items, args.originals, args.lineage, args.raw_benefit, triage, history_for=archived_history_paths,
                       window_summary=window_summary)
        atomic_json(private, triage)
        atomic_json(args.output, report)
        if args.window_summary:
            atomic_json(args.window_summary, window_summary)
    except (OSError, ValueError, KeyError, ExtractionError, SubprocessError) as error:
        parser.exit(1, f"치료재료 관계 생성 실패 ({type(error).__name__})\n")


if __name__ == "__main__":
    main()
