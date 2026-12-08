import gzip
import io
import json
from hashlib import sha256
from pathlib import Path

from drug_criteria.contracts.hira_products import (
    API_BASE, CATALOGUE_SCHEMA_VERSION, CATALOGUE_TRANSPORT, OPERATION, PRODUCTS_FILE, PROVENANCE_FILE,
    catalogue_blob, valid_product_date, validate_catalogue_count, validate_product, validate_product_source,
)
from drug_criteria.infra.common import atomic_json
from drug_criteria.infra.checked_files import write_bytes


def product_snapshot_path(data: Path, receipt: dict) -> Path:
    version = receipt.get("schema_version")
    if version in (2, CATALOGUE_SCHEMA_VERSION):
        return data / catalogue_blob(receipt["sha256"], compressed=version == CATALOGUE_SCHEMA_VERSION)
    return data / PRODUCTS_FILE


def products_fetched_on(data: Path) -> str:
    manifest = data / PROVENANCE_FILE
    if not manifest.is_file():
        return ""
    value = str(json.loads(manifest.read_bytes()).get("fetched_on") or "")
    if value and not valid_product_date(value):
        raise ValueError("약가기준 수집 영수증의 조회일 형식이 올바르지 않습니다.")
    return value


def read_products(data: Path, *, required=False, previous_count=0) -> list[dict]:
    manifest = data / PROVENANCE_FILE
    if not manifest.is_file() and not (data / PRODUCTS_FILE).is_file():
        if required:
            raise ValueError("약가기준 수집 자료와 매니페스트가 필요합니다.")
        return []
    receipt = json.loads(manifest.read_bytes())
    version = receipt.get("schema_version")
    if required or "schema_version" in receipt:
        versions = (CATALOGUE_SCHEMA_VERSION,) if required else (2, CATALOGUE_SCHEMA_VERSION)
        if (version not in versions or receipt.get("query") != {}
                or receipt.get("transport") != CATALOGUE_TRANSPORT or "preview_excluded" in receipt):
            raise ValueError("약가기준 수집 영수증에 전체 품목 조회가 확인되지 않습니다.")
    path = product_snapshot_path(data, receipt)
    raw = path.read_bytes()
    if (receipt["endpoint"] != API_BASE or receipt["operation"] != OPERATION
            or receipt["sha256"] != sha256(raw).hexdigest()):
        raise ValueError("약가기준 수집 자료의 출처 또는 SHA-256이 일치하지 않습니다.")
    try:
        rows = json.loads(gzip.decompress(raw) if version == CATALOGUE_SCHEMA_VERSION else raw)
    except (OSError, EOFError) as error:
        raise ValueError("압축 약가기준 수집 자료를 읽을 수 없습니다.") from error
    validate_catalogue_count(receipt["totalCount"], previous_count)
    if not isinstance(rows, list) or len(rows) != receipt["totalCount"]:
        raise ValueError("약가기준 수집 자료의 품목 형식 또는 총 건수가 일치하지 않습니다.")
    classified = 0
    for row in rows:
        validate_product(row)
        if version in (2, CATALOGUE_SCHEMA_VERSION):
            classified += validate_product_source(row)
    if version in (2, CATALOGUE_SCHEMA_VERSION) and 100 * classified < 99 * len(rows):
        raise ValueError("약효분류번호가 있는 약가기준 품목이 99% 미만입니다.")
    codes = {row["insurance_code"].upper() for row in rows}
    if "" in codes or len(codes) != len(rows) or receipt.get("insurance_codes") != len(codes):
        raise ValueError("약가기준 수집 자료의 고유 보험코드 수와 총 건수가 일치하지 않습니다.")
    return rows


def store_products(data: Path, rows: list[dict], fetched_on: str, *, previous_count=0) -> dict:
    manifest = data / PROVENANCE_FILE
    if manifest.is_file():
        previous_count = len(read_products(data))
    validate_catalogue_count(len(rows), previous_count)
    buffer = io.BytesIO()
    with gzip.GzipFile(filename="", mode="wb", fileobj=buffer, mtime=0) as archive:
        with io.TextIOWrapper(archive, encoding="utf-8", newline="\n") as stream:
            json.dump(rows, stream, ensure_ascii=False, indent=1)
            stream.write("\n")
    encoded = buffer.getvalue()
    receipt = {"schema_version": CATALOGUE_SCHEMA_VERSION, "fetched_on": fetched_on, "endpoint": API_BASE,
               "operation": OPERATION, "query": {}, "transport": CATALOGUE_TRANSPORT,
               "totalCount": len(rows), "insurance_codes": len(rows), "sha256": sha256(encoded).hexdigest()}
    path = product_snapshot_path(data, receipt)
    write_bytes(path, encoded)
    atomic_json(manifest, receipt)
    return receipt
