import argparse
import sys
from dataclasses import replace
from pathlib import Path

from drug_criteria.contracts.paths import BASE, DATA
from drug_criteria.contracts.publication import PublicationRecords, SourceParagraphError
from drug_criteria.infra.common import atomic_json, file_sha256, today_kst
from drug_criteria.site.build import build_output
from drug_criteria.site.inputs import load_site_inputs
from drug_criteria.site.publish import publish_output
from drug_criteria.storage.criteria_db import IngestedWrapsError, database_snapshot
from drug_criteria.storage.fingerprints import matches_ingest_run
from drug_criteria.storage.normalized import load_normalized
from drug_criteria.storage.publication import PUBLICATION_INPUTS, PublicationInputError, read_publication


class FingerprintWriteError(RuntimeError):
    pass


class HiraPublicationError(RuntimeError):
    pass


def prepare_publication(data_root: Path, documents: list[dict], snapshot: str | None,
                        paired: bool, include_hira: bool) -> PublicationRecords:
    from drug_criteria.verify.hira_snapshot import ingest_site_baselines
    from drug_criteria.ingest.publication import prepare_publication_records

    as_of = today_kst()
    try:
        hira = ingest_site_baselines(documents, data_root, as_of=as_of, required=include_hira)
    except FileNotFoundError as error:
        raise HiraPublicationError(f"HIRA 검증에 필요한 파일이 없습니다. {error.filename}") from error
    except (OSError, ValueError, KeyError, TypeError) as error:
        raise HiraPublicationError(f"HIRA 게시 입력을 검증할 수 없습니다. {error}") from error

    try:
        stored = read_publication(data_root, documents)
    except PublicationInputError:
        if not paired:
            raise
        stored = None

    if stored is not None and snapshot is None and not (data_root / "criteria.db").exists():
        if stored.hira_documents != hira:
            raise PublicationInputError()
        return replace(stored, hira_documents=hira, hira_as_of=as_of)

    if stored is None and paired and (data_root / PUBLICATION_INPUTS).exists():
        print("저장된 게시 입력을 확인할 수 없어 다시 조립합니다.", file=sys.stderr)

    prepared = prepare_publication_records(data_root, documents, hira, as_of, snapshot if paired else None)
    if paired and stored is not None and replace(stored, hira_as_of=as_of) != prepared:
        print("저장된 게시 입력이 DB 또는 HIRA 검토 기록과 달라 다시 조립합니다.", file=sys.stderr)
    return prepared


def publish(data_root: Path, public: Path, *, include_hira: bool = False, replace_output: bool = True) -> None:
    database = data_root / "criteria.db"
    normalized = data_root / "normalized"
    fingerprint = database.with_name("site-build.json")

    def prepare(staged):
        snapshot = database_snapshot(database)
        paired = snapshot is not None and matches_ingest_run(database, normalized, snapshot)
        documents = load_normalized(normalized)
        publication = prepare_publication(data_root, documents, snapshot, paired, include_hira)
        inputs = load_site_inputs(data_root, publication=publication, include_hira=include_hira)
        counts = build_output(staged, inputs)
        stamp = None
        if (replace_output and paired and snapshot == database_snapshot(database)
                and matches_ingest_run(database, normalized, snapshot)):
            stamp = {
                "db_sha256": snapshot,
                "index_sha256": {name: file_sha256(staged / name)
                                 for name in ("search-index.json", "documents-index.json")},
            }
        return counts, snapshot, stamp

    def finalize(result):
        _, _, stamp = result
        try:
            if stamp is not None:
                atomic_json(fingerprint, stamp)
            elif replace_output:
                fingerprint.unlink(missing_ok=True)
        except OSError as error:
            raise FingerprintWriteError(
                f"게시 색인 지문을 갱신하지 못했습니다. 경로는 {fingerprint}입니다."
            ) from error

    counts, snapshot, stamp = publish_output(public, prepare, finalize, replace_output=replace_output)
    if replace_output and snapshot is not None and stamp is None:
        print("경고: 정규화 문서와 검색 DB를 같은 수집 실행에서 생성했는지 확인할 수 없어 "
              "게시 색인 지문을 기록하지 않았습니다. `python ingest.py` 실행 후 `python build_site.py`를 실행하세요.",
              file=sys.stderr)
    records, items, pages, named_pages = counts
    print(f"고시 검색 결과 {records}건, MFDS 품목 {items}건, 기준 페이지 {pages}개 "
          f"(한글 이름 {named_pages}개) → {public}")


def main() -> None:
    parser = argparse.ArgumentParser(prog="python -m drug_criteria.cli.build_site")
    parser.add_argument("--output", type=Path, help="새 로컬 출력 디렉터리")
    parser.add_argument("--include-hira", action="store_true", help="HIRA 스냅샷이 없으면 빌드를 중단")
    args = parser.parse_args()
    if args.output is not None and (args.output.exists() or args.output.is_symlink()):
        parser.error("--output은 새 디렉터리여야 합니다")
    try:
        publish(DATA, args.output or BASE / "public", include_hira=args.include_hira, replace_output=args.output is None)
    except (FingerprintWriteError, HiraPublicationError, IngestedWrapsError, PublicationInputError,
            SourceParagraphError, FileNotFoundError) as error:
        raise SystemExit(str(error)) from None


if __name__ == "__main__":
    main()
