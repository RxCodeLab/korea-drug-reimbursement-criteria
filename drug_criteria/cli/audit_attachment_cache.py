import argparse
import json
import logging
import re
from pathlib import Path

from drug_criteria.contracts.research_paths import BENEFIT_RAW, HIRA_RAW
from drug_criteria.infra.attachment_urls import credential_bytes, credential_spellings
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


def rescan(root, patterns, credentials):
    checked = rejected = read_errors = 0

    def report(line):
        print(credentials.sub("***", line))

    def walk_error(error):
        nonlocal read_errors
        read_errors += 1
        path = Path(error.filename).relative_to(root) if error.filename else Path(".")
        report(f"{root.name}/{path}: 캐시 디렉터리를 읽을 수 없습니다")

    for folder, directories, filenames in root.walk(on_error=walk_error):
        directories.sort()
        for name in sorted(filenames):
            path = folder / name
            label = f"{root.name}/{path.relative_to(root)}"
            checked += 1
            try:
                if credentials.search(label):
                    raise ValueError
                scan_file(path, patterns)
            except (OSError, UnicodeError, ValueError, LookupError, TypeError):
                rejected += 1
                report(f"{label}: 거부됨 (인증정보 또는 읽기 오류)")
    report(f"{root.name} 검사 {checked}건, 통과 {checked - rejected}건, 거부 {rejected}건, 디렉터리 오류 {read_errors}건")
    return rejected + read_errors


class RescanLogFormatter(logging.Formatter):
    def __init__(self, credentials):
        super().__init__()
        self.credentials = credentials

    def format(self, record):
        return self.credentials.sub("***", super().format(record))


def main():
    parser = argparse.ArgumentParser(description="저장된 보험급여·HIRA 원본 캐시를 오프라인으로 다시 검사합니다")
    parser.add_argument("--rescan", action="store_true", required=True, help="캐시 파일 전체를 검사합니다")
    parser.add_argument("--data-dir", type=Path, default=BENEFIT_RAW.parent, help="원본 캐시를 포함한 데이터 경로")
    args = parser.parse_args()
    spellings = {spelling for _, forms in credential_spellings() for spelling in forms}
    credentials = re.compile("|".join(map(re.escape, sorted(spellings, key=lambda value: (-len(value), value))))
                             or r"(?!)")
    patterns = credential_bytes()
    logger = logging.getLogger("pypdf")
    handler = logging.StreamHandler()
    handler.setFormatter(RescanLogFormatter(credentials))
    previous = logger.level, logger.propagate, logger.handlers
    logger.setLevel(logging.ERROR)
    logger.propagate = False
    logger.handlers = [handler]
    try:
        return int(bool(sum(rescan(args.data_dir / cache.name, patterns, credentials)
                            for cache in (BENEFIT_RAW, HIRA_RAW))))
    finally:
        level, logger.propagate, logger.handlers = previous
        logger.setLevel(level)


if __name__ == "__main__":
    raise SystemExit(main())
