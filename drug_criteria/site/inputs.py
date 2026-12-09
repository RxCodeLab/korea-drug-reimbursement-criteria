import json
from dataclasses import dataclass, field
from pathlib import Path

from drug_criteria.contracts.publication import HiraPublicationError, PublicationInputError, PublicationRecords, hira_document
from drug_criteria.storage.class_names import CLASS_NAMES_PATH, resolve_class_headings
from drug_criteria.storage.hira_products import products_fetched_on, read_products
from drug_criteria.storage.hira_snapshot import digest, read_snapshot
from drug_criteria.storage.mfds_public import iter_mfds_records
from drug_criteria.storage.mfds_state import MfdsState


@dataclass(frozen=True)
class SiteInputs:
    documents: list[dict]
    hira_documents: list[dict]
    class_headings: dict[str, str]
    redirects: dict[str, str]
    last_success_date: str
    mfds_items: tuple[tuple[str, dict], ...] | None
    series_documents: list[dict] = field(default_factory=list)
    series_notes: dict[str, dict] = field(default_factory=dict)
    coverage: bytes | None = None
    hira_products: list[dict] = field(default_factory=list)
    hira_reviewed_through: str = ""
    restored_drug_text: dict = field(default_factory=dict)
    relations: list[dict] | None = None
    title_targets: dict = field(default_factory=dict)
    hira_products_fetched_on: str = ""
    mfds_checked_through: str = ""
    hira_faq: list[dict] = field(default_factory=list)
    newest_notices: dict = field(default_factory=dict)


def read_last_success_date(path: Path) -> str:
    if not path.is_file():
        return ""
    try:
        return str(json.loads(path.read_text(encoding="utf-8"))["last_success_date"])
    except (ValueError, KeyError, TypeError):
        raise RuntimeError(f"수집 상태 파일 형식이 올바르지 않습니다: {path}") from None


def load_site_inputs(data_root: Path, *, publication: PublicationRecords | None = None,
                     include_hira: bool = False, series_documents: list[dict] | None = None,
                     series_notes: dict[str, dict] | None = None) -> SiteInputs:
    if publication is None:
        raise PublicationInputError()
    snapshot = read_snapshot(data_root, required=include_hira)
    validate_hira_documents(snapshot, publication)

    names_path = data_root / CLASS_NAMES_PATH.name
    try:
        names = json.loads(names_path.read_text(encoding="utf-8"))["names"]
    except FileNotFoundError:
        raise FileNotFoundError(f"약제 분류명 파일이 없습니다. {names_path}") from None
    redirects_path = data_root / "page_redirects.json"
    redirects = json.loads(redirects_path.read_text(encoding="utf-8")) if redirects_path.exists() else {}
    items = data_root / "mfds" / "items"
    collected = read_last_success_date(data_root / "collection.json")
    return SiteInputs(
        publication.documents, publication.hira_documents,
        resolve_class_headings(publication.documents, names), redirects,
        collected,
        tuple(iter_mfds_records(items)) if items.is_dir() else None,
        series_documents or [], series_notes or {},
        hira_reviewed_through=snapshot[1]["as_of"] if snapshot else "", hira_products=read_products(data_root),
        hira_products_fetched_on=products_fetched_on(data_root),
        mfds_checked_through=str((MfdsState(sync_path=data_root / "mfds" / "sync.json").load_sync() or {})
                                 .get("last_change_date") or ""),
        newest_notices=read_newest_notices(data_root, collected),
    )


NOTICE_VERSIONS = {"": "versions.json", "mohw_benefit": "versions_benefit.json"}


def read_newest_notices(data_root: Path, as_of: str = "") -> dict[str, str]:
    newest = {}
    for series, name in NOTICE_VERSIONS.items():
        path = data_root / name
        if not path.is_file():
            continue
        versions = [row for row in json.loads(path.read_text(encoding="utf-8"))
                    if not as_of or row.get("시행일자", "") <= as_of]
        if versions:
            latest = max(versions, key=lambda row: (row["발령일자"], int(row["발령번호"].split("-")[-1])))
            newest[series] = latest["행정규칙일련번호"]
    return newest


def validate_hira_documents(snapshot: tuple[list[dict], dict] | None, publication: PublicationRecords) -> None:
    expected = []
    excluded = publication.hira_excluded_ids
    if snapshot is not None:
        rows, manifest = snapshot
        ids = [row["popup_id"] for row in rows]
        if (sorted(ids) != manifest["included_ids"] or digest(rows) != manifest["records_sha256"]
                or not excluded.issubset(ids)):
            raise HiraPublicationError("HIRA 스냅샷의 수록 목록 또는 원문이 매니페스트와 다릅니다.")
        expected = [hira_document(row) for row in rows if row["popup_id"] not in excluded]
    elif excluded:
        raise HiraPublicationError("HIRA 스냅샷 없이 제외 목록을 확인할 수 없습니다.")
    if publication.hira_documents != expected:
        raise HiraPublicationError("게시할 HIRA 문서가 스냅샷의 수록 목록과 다릅니다.")
