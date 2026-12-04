from __future__ import annotations

import fcntl
import json
import os
import shutil
import sys
import tempfile
from pathlib import Path

from drug_criteria.storage import criteria_source
from drug_criteria.search import indexes as site_indexes
from drug_criteria.site import pages as site_pages
from drug_criteria.storage.class_names import CLASS_NAMES_PATH, resolve_class_headings
from drug_criteria.infra.common import BASE, DATA, DB_PATH, atomic_json, file_sha256, matches_ingest_run
from drug_criteria.storage.criteria_source import (
    NORMALIZED, IngestedWrapsError, SourceParagraphError, database_snapshot, with_ingested_wraps,
)
from drug_criteria.site.data import (
    PRODUCT_STRIPPED, base_ingredient, brand_name, criteria_groups,
    criteria_names, ingredient_parts, korean_ingredient,
)
from drug_criteria.search.indexes import (
    name_aliases,
    CRITERIA_INDEX_FIELDS, DOCUMENT_INDEX_FIELDS, MFDS_BLOCK_ROWS, MFDS_GRAM,
    MFDS_GRAM_BUCKETS, MFDS_INDEX_DICT_FIELDS, MFDS_INDEX_FIELDS, MFDS_SHARD_FORMAT_VERSION,
    browser_record, build_index, encode_mfds_index, has_clean_current_text, withdrawal_label,
)
from drug_criteria.site.pages import (
    ASSETS, SITE_URL, criteria_page, criterion_body_html, identity_slug, intro_html, official_hira_url,
    page_heading, page_slugs, search_script, slugify, static_drug_list, unique_titles,
)


# Static files deployed as-is (e.g. search-engine verification files).
SITE_FILES = Path(__file__).resolve().parent / "static"
MFDS_ITEMS = DATA / "mfds" / "items"
COLLECTION_STATUS_PATH = DATA / "collection.json"
PUBLIC = BASE / "public"


class FingerprintWriteError(RuntimeError):
    pass


def load_normalized() -> list[dict]:
    return criteria_source.load_normalized(NORMALIZED)


def mfds_layout() -> site_indexes.MfdsLayout:
    return site_indexes.MfdsLayout(MFDS_BLOCK_ROWS, MFDS_GRAM_BUCKETS, MFDS_GRAM, MFDS_SHARD_FORMAT_VERSION)


def gram_bucket(gram: str) -> int:
    return site_indexes.gram_bucket(gram, MFDS_GRAM_BUCKETS)


def mfds_build_id(encoded: dict) -> str:
    return site_indexes.mfds_build_id(encoded, mfds_layout())


def write_mfds_shards(output, rows: list[list[object]], encoded: dict, build: str) -> None:
    site_indexes.write_mfds_shards(output, rows, encoded, build, mfds_layout())


def write_mfds_indexes(output, rows: list[list[object]]) -> str:
    return site_indexes.write_mfds_indexes(output, rows, mfds_layout())


def build_mfds_public(products: list[dict] | None = None, *, public: Path | None = None) -> tuple[list[list[object]], str]:
    return site_indexes.build_mfds_public(PUBLIC if public is None else public, MFDS_ITEMS, products, layout=mfds_layout())


def copy_static_files(*, public: Path | None = None) -> None:
    site_pages.copy_static_files(SITE_FILES, public=PUBLIC if public is None else public)


def last_success_label() -> str:
    return site_pages.last_success_label(COLLECTION_STATUS_PATH)


def build_criteria_pages(groups: list[list[dict]], footer_label: str,
                         names: dict[str, dict] | None = None, *,
                         class_headings: dict[str, str], public: Path | None = None) -> list[dict]:
    return site_pages.build_criteria_pages(
        groups, footer_label, names, class_headings=class_headings, public=PUBLIC if public is None else public,
    )


def render_index_page(catalog: list[dict], footer_label: str, documents: list[dict] | None = None,
                      latest_notice: str = "", mfds_build: str = "") -> str:
    return site_pages.render_index_page(
        catalog, footer_label, documents, latest_notice, mfds_build, product_suffixes=PRODUCT_STRIPPED,
    )


def build_output(public: Path, include_hira: bool, documents: list[dict]) -> tuple[int, int, int, int]:
    from drug_criteria.sources.hira.drug_site import ingest_site_baselines

    table_names = json.loads(CLASS_NAMES_PATH.read_text(encoding="utf-8"))["names"]
    class_headings = resolve_class_headings(documents, table_names)
    criteria_documents = documents.copy()
    criteria_documents.extend(ingest_site_baselines(documents, NORMALIZED.parent, required=include_hira))
    public.mkdir()
    copy_static_files(public=public)
    products: list[dict] = []
    mfds_rows, mfds_build = build_mfds_public(products, public=public)
    groups = criteria_groups(criteria_documents)
    names = criteria_names(groups, products)
    index = build_index(criteria_documents, names, class_headings=class_headings)
    site_indexes.write_search_indexes(public, index)
    footer_label = site_pages.latest_notice_label(documents) + last_success_label()
    catalog = build_criteria_pages(groups, footer_label, names, class_headings=class_headings, public=public)
    site_pages.write_annex_pages(criteria_documents, footer_label, public=public)
    site_pages.write_page_redirects(catalog, NORMALIZED.parent / "page_redirects.json", public=public)
    latest_notice = site_pages.latest_notice_date(documents)
    site_pages.write_crawler_files(
        [(SITE_URL, latest_notice)] + [(SITE_URL + entry["path"], entry["lastmod"]) for entry in catalog],
        public=public,
    )
    page = render_index_page(catalog, footer_label, documents, latest_notice, mfds_build)
    (public / "index.html").write_text(page + "\n", encoding="utf-8")
    return len(index), len(mfds_rows), len(catalog), len(names)


def recover_output() -> None:
    backups = sorted(PUBLIC.parent.glob(f".{PUBLIC.name}-*/previous"))
    if PUBLIC.is_symlink() or PUBLIC.is_file():
        return
    if PUBLIC.is_dir():
        for backup in backups:
            shutil.rmtree(backup.parent)
        return
    if len(backups) > 1:
        raise RuntimeError(f"복구할 게시물 백업이 여러 개입니다: {', '.join(map(str, backups))}")
    if backups:
        backup = backups[0]
        backup.rename(PUBLIC)
        shutil.rmtree(backup.parent)


def main(*, include_hira: bool = False, replace_output: bool = True) -> None:
    parent_fd = os.open(PUBLIC.parent, os.O_RDONLY)
    try:
        fcntl.flock(parent_fd, fcntl.LOCK_EX)
        if replace_output:
            recover_output()
        if PUBLIC.is_symlink() or (PUBLIC.exists() and (not replace_output or not PUBLIC.is_dir())):
            raise FileExistsError(f"출력 디렉터리를 바꿀 수 없습니다: {PUBLIC}")
        staging = Path(tempfile.mkdtemp(prefix=f".{PUBLIC.name}-", dir=PUBLIC.parent))
        staged = staging / "site"
        previous = staging / "previous"
        published = False
        try:
            snapshot = database_snapshot(DB_PATH)
            paired = snapshot is not None and matches_ingest_run(DB_PATH, NORMALIZED, snapshot)
            documents = load_normalized()
            if paired:
                criteria_documents = with_ingested_wraps(documents, DB_PATH)
            else:
                criteria_documents = [criteria_source.with_source_paragraphs(
                    document, NORMALIZED.parent / "raw"
                ) for document in documents]
            records, items, pages, named_pages = build_output(staged, include_hira, criteria_documents)
            build = None
            if (replace_output and paired and snapshot == database_snapshot(DB_PATH)
                    and matches_ingest_run(DB_PATH, NORMALIZED, snapshot)):
                build = {
                    "db_sha256": snapshot,
                    "index_sha256": {name: file_sha256(staged / name)
                                     for name in ("search-index.json", "documents-index.json")},
                }
            fingerprint = DB_PATH.with_name("site-build.json")
            try:
                if PUBLIC.exists():
                    PUBLIC.rename(previous)
                staged.rename(PUBLIC)
                try:
                    if build is not None:
                        atomic_json(fingerprint, build)
                    elif replace_output:
                        fingerprint.unlink(missing_ok=True)
                except OSError as error:
                    raise FingerprintWriteError(f"게시 색인 지문을 갱신하지 못했습니다. 경로는 {fingerprint}입니다.") from error
                published = True
            except BaseException as error:
                try:
                    if not staged.exists():
                        PUBLIC.rename(staged)
                    if previous.exists():
                        previous.rename(PUBLIC)
                except BaseException as restore_error:
                    raise RuntimeError(f"게시 실패: {error}. 백업 복원 실패: {restore_error}. 백업: {previous}") from error
                raise
            if replace_output and snapshot is not None and build is None:
                print("경고: 정규화 문서와 검색 DB를 같은 수집 실행에서 생성했는지 확인할 수 없어 "
                      "게시 색인 지문을 기록하지 않았습니다. `python ingest.py` 실행 후 `python build_site.py`를 실행하세요.",
                      file=sys.stderr)
        finally:
            if published or not previous.exists():
                shutil.rmtree(staging)
    finally:
        os.close(parent_fd)
    print(f"wrote {records} search records, {items} MFDS items and "
          f"{pages} criteria pages ({named_pages} with Korean names) to {PUBLIC}")


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, help="새 로컬 출력 디렉터리")
    parser.add_argument("--include-hira", action="store_true", help="HIRA 스냅샷이 없으면 빌드를 중단")
    args = parser.parse_args()
    if args.output is not None:
        if args.output.exists() or args.output.is_symlink():
            parser.error("--output은 새 디렉터리여야 합니다")
        PUBLIC = args.output
    try:
        main(include_hira=args.include_hira, replace_output=args.output is None)
    except (FingerprintWriteError, IngestedWrapsError, SourceParagraphError) as error:
        raise SystemExit(str(error)) from None
