import argparse
from pathlib import Path
from subprocess import SubprocessError

from drug_criteria.infra.common import atomic_json
from drug_criteria.l1.material_sample import build_sample_ledger
from drug_criteria.verify.audit_output import private_audit_path


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("originals", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    try:
        output_path = private_audit_path(args.output)
    except (OSError, ValueError, SubprocessError) as error:
        parser.error(f"비공개 표본 저장 경로를 확인할 수 없습니다 ({type(error).__name__}).")
    ledger = build_sample_ledger(args.originals)
    atomic_json(output_path, ledger)


if __name__ == "__main__":
    main()
