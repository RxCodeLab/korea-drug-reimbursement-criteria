import argparse
from pathlib import Path
from subprocess import SubprocessError

from drug_criteria.infra.common import atomic_json
from drug_criteria.l1.material_history import WINDOWS
from drug_criteria.verify.audit_output import private_audit_path
from drug_criteria.verify.material_history import build_window
from drug_criteria.verify.material_snapshot import build_checked_ledger


def main():
    parser = argparse.ArgumentParser(description="검토된 치료재료 과거 구간을 별도 원장으로 생성합니다.")
    parser.add_argument("originals", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("measurements", type=Path)
    args = parser.parse_args()
    try:
        outputs = [private_audit_path(args.output / f"ledger-{source[3]}.json") for source, _, _ in WINDOWS]
        if args.measurements.resolve() in {path.resolve() for path in outputs}:
            raise ValueError("원장과 실측 집계 경로가 같습니다.")
        measurements = []
        october = build_checked_ledger(args.originals)
        for (source, covered_until, excluded_codes), output in zip(WINDOWS, outputs, strict=True):
            data, measures = build_window(args.originals, source, covered_until, excluded_codes, october=october)
            atomic_json(output, data)
            measurements.append(measures)
        atomic_json(args.measurements, measurements)
    except (OSError, ValueError, SubprocessError) as error:
        parser.exit(1, f"치료재료 과거 원장 생성 실패 ({error})\n")


if __name__ == "__main__":
    main()
