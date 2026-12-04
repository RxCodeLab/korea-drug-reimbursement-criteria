import argparse
import json
import logging
from pathlib import Path

from drug_criteria.contracts.research_paths import BENEFIT_RAW, HIRA_RAW
from drug_criteria.infra.attachment_urls import credential_bytes
from drug_criteria.infra.common import validate_credential_fields
from drug_criteria.sources.hira.cache import validate_cache_payload


def scan_file(path, patterns):
    payload = path.read_bytes()
    metadata = path.with_suffix(path.suffix + ".charset.json")
    charset = json.loads(metadata.read_text(encoding="utf-8")) if metadata.exists() else None
    text = validate_cache_payload(payload, charset, patterns=patterns)
    suffix = path.suffix.lower()
    if text is not None and suffix in {".json", ".jsonl"}:
        for entry in text.splitlines() if suffix == ".jsonl" else [text]:
            if entry.strip() or suffix == ".json":
                validate_credential_fields(json.loads(entry))


def rescan(root, patterns):
    checked = rejected = read_errors = 0

    def walk_error(error):
        nonlocal read_errors
        read_errors += 1
        path = Path(error.filename).relative_to(root) if error.filename else Path(".")
        print(f"{root.name}/{path}: 캐시 디렉터리를 읽을 수 없습니다")

    for folder, directories, filenames in root.walk(on_error=walk_error):
        directories.sort()
        for name in sorted(filenames):
            path = folder / name
            checked += 1
            try:
                scan_file(path, patterns)
            except (OSError, UnicodeError, ValueError, LookupError, TypeError):
                rejected += 1
                print(f"{root.name}/{path.relative_to(root)}: 거부됨 (인증정보 또는 읽기 오류)")
    print(f"{root.name} 검사 {checked}건, 통과 {checked - rejected}건, 거부 {rejected}건, 디렉터리 오류 {read_errors}건")
    return rejected + read_errors


def main():
    parser = argparse.ArgumentParser(description="저장된 보험급여·HIRA 원본 캐시를 오프라인으로 다시 검사합니다")
    parser.add_argument("--rescan", action="store_true", required=True, help="캐시 파일 전체를 검사합니다")
    parser.add_argument("--data-dir", type=Path, default=BENEFIT_RAW.parent, help="원본 캐시를 포함한 데이터 경로")
    args = parser.parse_args()
    logging.getLogger("pypdf").setLevel(logging.ERROR)
    patterns = credential_bytes()
    return int(bool(sum(rescan(args.data_dir / cache.name, patterns) for cache in (BENEFIT_RAW, HIRA_RAW))))


if __name__ == "__main__":
    raise SystemExit(main())
