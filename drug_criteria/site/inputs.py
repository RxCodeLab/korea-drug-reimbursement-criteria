import json
from dataclasses import dataclass
from pathlib import Path

from drug_criteria.contracts.criterion_text import needs_source_paragraphs
from drug_criteria.contracts.publication import PublicationRecords
from drug_criteria.storage.class_names import CLASS_NAMES_PATH, resolve_class_headings
from drug_criteria.storage.hira_snapshot import read_snapshot
from drug_criteria.storage.mfds_public import iter_mfds_records
from drug_criteria.storage.normalized import load_normalized
from drug_criteria.storage.publication import read_publication


@dataclass(frozen=True)
class SiteInputs:
    documents: list[dict]
    hira_documents: list[dict]
    hira_snapshot: tuple[list[dict], dict] | None
    class_headings: dict[str, str]
    redirects: dict[str, str]
    last_success_date: str
    mfds_items: tuple[tuple[str, dict], ...] | None


def read_last_success_date(path: Path) -> str:
    if not path.is_file():
        return ""
    try:
        return str(json.loads(path.read_text(encoding="utf-8"))["last_success_date"])
    except (ValueError, KeyError, TypeError):
        raise RuntimeError(f"수집 상태 파일 형식이 올바르지 않습니다: {path}") from None


def load_site_inputs(data_root: Path, *, publication: PublicationRecords | None = None,
                     include_hira: bool = False) -> SiteInputs:
    hira_snapshot = read_snapshot(data_root, required=include_hira)
    if publication is None:
        documents = load_normalized(data_root / "normalized")
        publication = read_publication(data_root, documents)
        if publication is None:
            if hira_snapshot is not None or any(
                needs_source_paragraphs(entry) for document in documents for entry in document["entries"]
                if "criterion_wraps" not in entry
            ):
                raise RuntimeError("게시 입력을 확인할 수 없습니다. `python ingest.py`를 실행하세요.")
            publication = PublicationRecords(documents, [], None, None)

    names_path = data_root / CLASS_NAMES_PATH.name
    try:
        names = json.loads(names_path.read_text(encoding="utf-8"))["names"]
    except FileNotFoundError:
        raise FileNotFoundError(f"약제 분류명 파일이 없습니다. {names_path}") from None
    redirects_path = data_root / "page_redirects.json"
    redirects = json.loads(redirects_path.read_text(encoding="utf-8")) if redirects_path.exists() else {}
    items = data_root / "mfds" / "items"
    return SiteInputs(
        publication.documents, publication.hira_documents, hira_snapshot,
        resolve_class_headings(publication.documents, names), redirects,
        read_last_success_date(data_root / "collection.json"),
        tuple(iter_mfds_records(items)) if items.is_dir() else None,
    )
