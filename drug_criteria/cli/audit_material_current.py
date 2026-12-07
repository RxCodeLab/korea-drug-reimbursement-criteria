import argparse
from pathlib import Path
from subprocess import SubprocessError

from drug_criteria.infra.common import atomic_json
from drug_criteria.verify.audit_output import private_audit_path
from drug_criteria.verify.material_current import build_current


def main():
    parser = argparse.ArgumentParser(description="12월 복지부 별지와 비공개 참조 목록의 차이를 집계합니다.")
    parser.add_argument("originals", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--audit-output", type=Path, required=True)
    args = parser.parse_args()
    try:
        path = private_audit_path(args.audit_output)
        if path.resolve() == args.output.resolve():
            raise ValueError("집계와 비공개 검토 경로가 같습니다.")
        audit = []
        result = build_current(args.originals, audit)
        atomic_json(path, audit)
        atomic_json(args.output, result)
    except (OSError, ValueError, KeyError, SubprocessError) as error:
        parser.exit(1, f"12월 별지 대조 실패 ({type(error).__name__})\n")


if __name__ == "__main__":
    main()
