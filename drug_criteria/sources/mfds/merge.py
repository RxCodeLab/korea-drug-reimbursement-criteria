import json
from pathlib import Path

from drug_criteria.contracts.criteria_constants import (
    DOC_SPECS,
    EE,
    WHITESPACE,
    DocSpec,
    MFDS_SCHEMA_VERSION as SCHEMA_VERSION,
    mfds_history_complete,
    mfds_history_revision,
)
from drug_criteria.infra.common import DATE_YYYYMMDD, atomic_json
from drug_criteria.parsing.mfds_text import NORMALIZER_VERSION, content_sha256, normalize_ee
from drug_criteria.sources.mfds.history_html import DETAIL_URL
from drug_criteria.infra.clock import now_utc


def revision_key(text: str) -> str:
    """개정 동일성 키. API 본문과 변경이력 본문은 띄어쓰기만 다르게 오는 경우가 있어(저장 품목의 1%)
    해시만 비교하면 같은 효능·효과가 개정 두 건으로 보인다. 저장 해시는 그대로 두고 비교에만 쓴다."""
    return WHITESPACE.sub("", text)


def _normalizer_version(revision: dict) -> int:
    try:
        return int(revision.get("normalizer_version") or 0)
    except (TypeError, ValueError):
        return 0


def scalar_fields(item: dict, seq: str) -> dict:
    permit_date = str(item.get("ITEM_PERMIT_DATE") or "").strip()
    cancel_date = str(item.get("CANCEL_DATE") or "").strip()
    cancel_name = str(item.get("CANCEL_NAME") or "").strip()
    if not DATE_YYYYMMDD.match(permit_date):
        permit_date = ""
    return {
        "schema_version": SCHEMA_VERSION,
        "complete": True,
        "item_seq": seq,
        "item_name": str(item.get("ITEM_NAME") or "").strip(),
        "entp_name": str(item.get("ENTP_NAME") or "").strip(),
        "permit_date": permit_date,
        "cancel_date": cancel_date,
        "status": cancel_name or ("취소" if cancel_date else "정상"),
        "main_item_ingr": str(item.get("MAIN_ITEM_INGR") or "").strip(),
        "main_item_ingr_eng": str(item.get("MAIN_INGR_ENG") or "").strip(),
        "edi_code": str(item.get("EDI_CODE") or "").strip(),
        "atc_code": str(item.get("ATC_CODE") or "").strip(),
        **({"class_no": str(number).strip()} if (number := item.get("CLASS_NO")) else {}),
        "source_url": f"{DETAIL_URL}?itemSeq={seq}",
    }


def _api_doc_id(revision: dict, spec: DocSpec) -> str:
    return revision.get("api_doc_id", revision.get(spec.doc_id, ""))



def _merge_current(spec: DocSpec, revisions: list[dict], text: str, doc_id: str, seq: str,
                   observed_at: str) -> str:
    digest = content_sha256(text)
    key = revision_key(text)
    known = next(
        (r for r in revisions if r.get("content_sha256") == digest or revision_key(str(r.get(spec.text) or "")) == key),
        None,
    )
    if (known is None and revisions and doc_id and _api_doc_id(revisions[0], spec) == doc_id
            and _normalizer_version(revisions[0]) < NORMALIZER_VERSION):
        known = revisions[0]
        known[spec.text] = text
        known["content_sha256"] = digest
        known["revision_id"] = f"{seq}-{digest[:8]}"
    if known is not None:
        status = "unchanged" if revisions[0] is known else "changed"
        known["normalizer_version"] = NORMALIZER_VERSION
        if doc_id and doc_id != _api_doc_id(known, spec):
            known.pop("api_doc_id", None)
            if doc_id != known.get(spec.doc_id):
                known.pop("official_revision_date", None)
            known[spec.doc_id] = doc_id
        else:
            known.setdefault(spec.doc_id, doc_id)
        if revisions[0] is not known:
            revisions.remove(known)
            revisions.insert(0, known)
        return status
    revisions.insert(0, {
        "revision_id": f"{seq}-{digest[:8]}",
        "content_sha256": digest,
        spec.text: text,
        spec.doc_id: doc_id,
        "normalizer_version": NORMALIZER_VERSION,
        "first_observed_at": observed_at,
        "last_observed_at": observed_at,
    })
    return "changed" if len(revisions) > 1 else "new"


def merge_item(item: dict, items_dir: Path, observed_at: str) -> str:
    return merge_item_docs(item, items_dir, observed_at)["EE"]


def merge_item_docs(item: dict, items_dir: Path, observed_at: str) -> dict[str, str]:
    seq = str(item.get("ITEM_SEQ") or "").strip()
    if not seq:
        raise RuntimeError("ITEM_SEQ가 없는 항목은 저장할 수 없습니다")
    path = items_dir / f"{seq}.json"
    existing = None
    if path.exists():
        try:
            loaded = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            loaded = None
        if isinstance(loaded, dict):
            existing = loaded
    record = scalar_fields(item, seq)
    previous = existing or {}
    if "class_no" not in record and previous.get("class_no"):
        record["class_no"] = previous["class_no"]
    metadata_changed = any(previous.get(key) != value for key, value in record.items())
    statuses: dict[str, str] = {}
    for spec in DOC_SPECS:
        old_revisions = previous.get(spec.revisions) or []
        revisions = [r.copy() for r in old_revisions if isinstance(r, dict)]
        previous_revision = mfds_history_revision(revisions[0], spec) if revisions else None
        text = normalize_ee(item.get(f"{spec.doc_type}_DOC_DATA"))
        if spec is not EE and not text:
            statuses[spec.doc_type] = "unchanged" if revisions else "absent"
        else:
            doc_id = str(item.get(f"{spec.doc_type}_DOC_ID") or "").strip()
            statuses[spec.doc_type] = _merge_current(spec, revisions, text, doc_id, seq, observed_at)
            if revisions != old_revisions or (spec is EE and metadata_changed):
                revisions[0]["last_observed_at"] = observed_at
        fetched_at = str(previous.get(spec.fetched_at) or "").strip()
        if revisions and mfds_history_revision(revisions[0], spec) != previous_revision:
            fetched_at = ""
        if fetched_at:
            record[spec.fetched_at] = fetched_at
            if previous.get(spec.fetched_at + "_verified") is True:
                record[spec.fetched_at + "_verified"] = True
            if spec.history_revision in previous:
                record[spec.history_revision] = previous[spec.history_revision]
        if revisions or spec is EE:
            record[spec.revisions] = revisions
    if record != existing:
        atomic_json(path, record)
    return statuses


def merge_history(
    item_seq: str, history: list[dict], items_dir: Path, observed_at: str | None = None, spec: DocSpec = EE,
) -> int:
    """허가이력을 병합한다.

    API가 현행으로 보고한 개정에는 official_revision_date가 없어 날짜 역순 정렬에서
    과거 개정에 밀리므로, 정렬 뒤에도 맨 앞에 오도록 고정한다. 수집 시각을
    history_fetched_at에 남겨 다음 실행이 재수집 대상을 판단하게 한다.

    같은 ee_doc_id(MFDS 허가사항 문서 식별자)를 가진 레코드가 이미 있는데 저장된
    normalizer_version이 지금보다 낮으면, 허가사항이 실제로 바뀐 게 아니라 normalize_ee
    로직이 바뀌어 같은 원문의 추출 결과만 달라진 것이다(실측: 투엑스비듀얼정 202003660).
    이 경우 새 개정을 추가하지 않고 기존 레코드의 본문만 최신 정규화 결과로 갱신해,
    재수집 때마다 가짜 개정이 쌓이는 것을 막는다. 버전이 이미 최신인데 ee_doc_id가 같고
    텍스트가 다른 경우는(예: 202107475처럼 API가 같은 순번에 다른 문서를 돌려준 사례) 실제
    개정으로 보고 새 레코드를 추가한다 — doc_id만으로 병합하면 서로 다른 개정이 뭉개진다.
    """
    path = items_dir / f"{item_seq}.json"
    item = json.loads(path.read_text(encoding="utf-8"))
    revisions = item.setdefault(spec.revisions, [])
    current = revisions[0] if revisions else None
    by_key = {revision_key(revision[spec.text]): revision for revision in revisions}
    by_doc_id = {
        str(revision.get(spec.doc_id) or "").strip(): revision
        for revision in revisions
        if str(revision.get(spec.doc_id) or "").strip() and _normalizer_version(revision) < NORMALIZER_VERSION
    }
    added = 0
    for official in history:
        official_doc_id = str(official.get(spec.doc_id) or "").strip()
        existing = by_key.get(revision_key(official[spec.text]))
        migrated = False
        if existing is None and official_doc_id:
            existing = by_doc_id.get(official_doc_id)
            migrated = existing is not None
        if existing is not None:
            if migrated:
                by_key.pop(revision_key(existing[spec.text]), None)
                existing[spec.text] = official[spec.text]
                existing["content_sha256"] = official["content_sha256"]
                existing["revision_id"] = official["revision_id"]
                existing["normalizer_version"] = official.get("normalizer_version", NORMALIZER_VERSION)
                by_key[revision_key(official[spec.text])] = existing
                by_doc_id.pop(official_doc_id, None)
            if existing.get(spec.doc_id) != official[spec.doc_id]:
                existing.setdefault("api_doc_id", existing.get(spec.doc_id, ""))
            existing[spec.doc_id] = official[spec.doc_id]
            existing["official_revision_date"] = official["official_revision_date"]
            continue
        revisions.append(official)
        by_key[revision_key(official[spec.text])] = official
        added += 1
    revisions.sort(
        key=lambda revision: (
            revision is current,
            revision.get("official_revision_date", ""),
            revision["first_observed_at"],
        ),
        reverse=True,
    )
    if not revisions and spec is not EE:
        del item[spec.revisions]
    item[spec.fetched_at] = observed_at or now_utc()
    item[spec.fetched_at + "_verified"] = True
    if current is not None:
        item[spec.history_revision] = mfds_history_revision(current, spec)
    atomic_json(path, item)
    return added


def history_pending(item_seq: str, items_dir: Path, spec: DocSpec = EE, *, require_verified=False) -> bool:
    try:
        item = json.loads((items_dir / f"{item_seq}.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return True
    revisions = item.get(spec.revisions) or []
    if spec is not EE and not revisions:
        return False
    if require_verified:
        return not mfds_history_complete(item, spec)
    fetched_at = str(item.get(spec.fetched_at) or "").strip()
    if not fetched_at or not revisions:
        return not fetched_at
    current = revisions[0]
    if spec.history_revision in item:
        return item[spec.history_revision] != mfds_history_revision(current, spec)
    first_observed_at = current["first_observed_at"]
    return first_observed_at > fetched_at or (
        current["last_observed_at"] >= fetched_at
        and any(first_observed_at <= revision["first_observed_at"] <= fetched_at for revision in revisions[1:])
    )
