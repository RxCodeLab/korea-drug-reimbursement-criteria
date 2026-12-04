import argparse
import json
from pathlib import Path

from drug_criteria.contracts.research_paths import BENEFIT_NORMALIZED, BENEFIT_RAW, BENEFIT_VERSIONS
from drug_criteria.infra.common import validate_credential_fields
from drug_criteria.infra.checked_files import write_checked_json
from drug_criteria.l1.benefit_inputs import manifest_sha256, parse_notice
from drug_criteria.parsing.benefit import PARSER_VERSION
from drug_criteria.sources.law.benefit import completed_benefit_meta_valid, version_dir


def main():
    parser = argparse.ArgumentParser(prog="python -m drug_criteria.cli.parse_benefit", description="보험급여 대비표의 개정 근거를 추출합니다")
    parser.add_argument("--available", action="store_true", help="다운로드된 버전만 먼저 파싱")
    parser.add_argument("--resume", action="store_true", help="동일한 첨부 목록으로 완료된 파싱을 재사용")
    parser.add_argument("--output-dir", type=Path, default=BENEFIT_NORMALIZED, help="정규화 출력 경로")
    parser.add_argument("--versions", type=Path, default=BENEFIT_VERSIONS, help="보험급여 연혁 경로")
    parser.add_argument("--raw-dir", type=Path, default=BENEFIT_RAW, help="고시 원본 캐시 경로")
    args = parser.parse_args()
    versions = json.loads(args.versions.read_text(encoding="utf-8"))
    for version in versions:
        seq = version["행정규칙일련번호"]
        meta = version_dir(version, args.raw_dir) / "meta.json"
        if args.available and not meta.exists():
            continue
        output = args.output_dir / f"{seq}.json"
        if args.resume and output.exists() and meta.exists():
            existing = json.loads(output.read_text(encoding="utf-8"))
            if ("effective_rules" in existing and existing.get("parser_version") == PARSER_VERSION
                    and existing.get("manifest_sha256") == manifest_sha256(meta)
                    and completed_benefit_meta_valid(meta, version)):
                validate_credential_fields(existing)
                print(seq, "기존 파싱 재사용", flush=True)
                continue
        parsed = parse_notice(version, args.raw_dir)
        write_checked_json(output, parsed)
        print(seq, parsed["counts"], f"미배치 {len(parsed['unplaced'])}건", flush=True)


if __name__ == "__main__":
    main()
