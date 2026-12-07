import argparse
import json
from pathlib import Path
from subprocess import SubprocessError

from drug_criteria.infra.common import atomic_json
from drug_criteria.verify.audit_output import private_audit_path
from drug_criteria.verify.material_snapshot import build_checked_ledger


def main():
    parser = argparse.ArgumentParser(description="국가법령정보센터 원문으로 치료재료 원장을 생성합니다.")
    parser.add_argument("originals", type=Path, help="고시 첨부를 내려받은 비공개 디렉터리")
    parser.add_argument("output", type=Path, help="생성할 비공개 원장 JSON 경로")
    parser.add_argument("--field-audit", type=Path, help="공식 원본의 값·날짜 좌표를 기록할 비공개 경로")
    args = parser.parse_args()
    try:
        ledger_path = private_audit_path(args.output)
        audit_path = private_audit_path(args.field_audit) if args.field_audit else None
        if audit_path and audit_path.resolve() == ledger_path.resolve():
            raise ValueError("원장과 필드 감사 경로가 같습니다.")
        audit = []
        data, counts = build_checked_ledger(args.originals, audit=audit)
        atomic_json(ledger_path, data)
        if audit_path:
            atomic_json(audit_path, audit)
    except (OSError, ValueError, ImportError, SubprocessError) as error:
        parser.exit(1, f"치료재료 원장 생성 실패 ({error})\n")
    print(json.dumps(counts, ensure_ascii=False, sort_keys=True))


if __name__ == "__main__":
    main()
