from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime
from pathlib import Path
from typing import Iterable

from drug_criteria.infra.common import validate_credential_fields, validate_mfds_source
from drug_criteria.contracts.criteria_constants import EE, MFDS_SCHEMA_VERSION, UD, DocSpec
from drug_criteria.storage.mfds import ITEMS_DIR


MFDS_PRODUCT_COLUMNS = (
    "item_seq", "item_name", "entp_name", "permit_date", "cancel_date", "status", "main_item_ingr",
    "main_item_ingr_eng", "edi_code", "atc_code", "source_url",
)


def _validate_mfds_date(value: str, *, legacy: bool = False) -> None:
    if legacy and re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
        value = value.replace("-", "")
    if not re.fullmatch(r"[0-9]{8}", value):
        raise ValueError("날짜는 YYYYMMDD 형식이어야 합니다")
    datetime.strptime(value, "%Y%m%d")


def _validate_mfds_timestamp(value: object) -> datetime:
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z", value):
        raise ValueError("관찰 시각은 UTC ISO 형식이어야 합니다")
    return datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ")


def _validate_mfds_revisions(item: dict, spec: DocSpec, label: str) -> None:
    revisions = item.get(spec.revisions, [])
    if not isinstance(revisions, list) or (spec is EE and not revisions):
        raise ValueError(f"{label} 이력 형식이 잘못되었습니다")
    if spec.fetched_at in item:
        _validate_mfds_timestamp(item[spec.fetched_at])
    seen: set[str] = set()
    for revision in revisions:
        if not isinstance(revision, dict) or not isinstance(revision.get(spec.text), str):
            raise ValueError(f"{label} 개정 형식이 잘못되었습니다")
        text = revision[spec.text]
        content_hash = revision["content_sha256"]
        if hashlib.sha256(text.encode("utf-8")).hexdigest() != content_hash:
            raise ValueError(f"{label} SHA-256이 일치하지 않습니다")
        if revision["revision_id"] != f"{item['item_seq']}-{content_hash[:8]}":
            raise ValueError("허가사항 개정 식별자가 일치하지 않습니다")
        if content_hash in seen:
            raise ValueError(f"같은 {label} 개정이 중복되었습니다")
        seen.add(content_hash)
        if not isinstance(revision[spec.doc_id], str):
            raise ValueError(f"{label} 문서 식별자 형식이 잘못되었습니다")
        first = _validate_mfds_timestamp(revision["first_observed_at"])
        last = _validate_mfds_timestamp(revision["last_observed_at"])
        if first > last:
            raise ValueError("관찰 시각의 순서가 올바르지 않습니다")
        if "official_revision_date" in revision:
            _validate_mfds_date(revision["official_revision_date"], legacy=spec is EE)
        validate_mfds_source(revision)


def read_mfds_item(path: Path) -> dict:
    item = json.loads(path.read_text(encoding="utf-8"))
    if (not isinstance(item, dict) or type(item.get("schema_version")) is not int
            or item["schema_version"] != MFDS_SCHEMA_VERSION or item.get("complete") is not True):
        raise ValueError("식약처 품목 스키마가 일치하지 않습니다")
    for column in MFDS_PRODUCT_COLUMNS:
        if not isinstance(item.get(column), str):
            raise ValueError(f"식약처 품목 필드가 없거나 형식이 잘못되었습니다: {column}")
    if not re.fullmatch(r"[0-9]+", item["item_seq"]) or item["item_seq"] != path.stem:
        raise ValueError("파일명과 품목기준코드가 다릅니다")
    validate_mfds_source(item)
    for field in ("permit_date", "cancel_date"):
        if item[field]:
            _validate_mfds_date(item[field])
    _validate_mfds_revisions(item, EE, "효능·효과")
    _validate_mfds_revisions(item, UD, "용법·용량")
    validate_credential_fields(item)
    return item


def validate_mfds_items(items_dir: Path = ITEMS_DIR) -> list[str]:
    errors: list[str] = []
    for path in sorted(items_dir.glob("*.json")):
        try:
            read_mfds_item(path)
        except (OSError, KeyError, TypeError, ValueError) as exc:
            errors.append(f"{path}: {exc}")
    return errors


def read_mfds_cautions(path: Path) -> Iterable[dict]:
    seen: set[str] = set()
    with path.open(encoding="utf-8") as source:
        for number, line in enumerate(source, start=1):
            try:
                caution = json.loads(line)
                fields = ("item_seq", "text", "doc_id", "observed_at")
                if not isinstance(caution, dict) or any(not isinstance(caution.get(key), str) for key in fields):
                    raise ValueError("주의사항 필드가 없거나 형식이 잘못되었습니다")
                sequence = caution["item_seq"]
                if not re.fullmatch(r"[0-9]+", sequence) or sequence in seen:
                    raise ValueError("주의사항 품목기준코드가 잘못되었거나 중복되었습니다")
                _validate_mfds_timestamp(caution["observed_at"])
                validate_mfds_source(caution)
                validate_credential_fields(caution)
                seen.add(sequence)
            except (TypeError, ValueError) as exc:
                raise ValueError(f"{path}:{number}: {exc}") from None
            yield caution
    if not seen:
        raise ValueError(f"{path}: 주의사항 목록이 비어 있습니다")
