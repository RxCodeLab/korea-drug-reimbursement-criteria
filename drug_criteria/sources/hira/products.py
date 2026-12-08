import time
import urllib.parse
from xml.etree import ElementTree

from drug_criteria.contracts.hira_products import (
    API_BASE, API_FIELDS, CATALOGUE_TRANSPORT, OPERATION, PRODUCT_FIELDS, validate_product,
)
from drug_criteria.infra.common import http_get


PAGE_SIZE = 3000
CATALOG_FILTER = CATALOGUE_TRANSPORT


def parse_page(content: bytes) -> tuple[int, int, list[dict]]:
    root = ElementTree.fromstring(content)
    body = root.find("body")
    if root.tag != "response" or root.findtext("header/resultCode") != "00" or body is None:
        raise ValueError("약가기준 API가 정상 응답을 반환하지 않았습니다.")
    rows = []
    items = body.find("items")
    if items is not None:
        for item in items.findall("item"):
            fields = {field.tag: field.text or "" for field in item}
            if len(fields) != len(item) or any(len(field) or field.attrib for field in item):
                raise ValueError("약가기준 API의 품목 필드 형식을 확인할 수 없습니다.")
            row = {name: fields.get(field, "").strip()
                   for name, field in zip(PRODUCT_FIELDS, API_FIELDS, strict=True)}
            row["source_fields"] = fields
            if class_no := fields.get("meftDivNo", "").strip():
                row["class_no"] = class_no
            if item.find("mdsCd") is None and item.find("itmNm") is None:
                raise ValueError("약가기준 API의 품목 형식을 확인할 수 없습니다.")
            rows.append(row)
    return int(body.findtext("pageNo")), int(body.findtext("totalCount")), rows


def checked_page(result, page: int, size: int):
    returned, total, rows = result
    if returned != page or total < 0 or len(rows) != max(0, min(size, total - (page - 1) * size)):
        raise RuntimeError("약가기준 API 페이지 또는 품목 건수가 일치하지 않습니다.")
    return result


def fetch_page(key: str, page: int, size: int, filters: dict) -> tuple[int, int, list[dict]]:
    params = {"ServiceKey": urllib.parse.unquote(key), "pageNo": page, "numOfRows": size, **filters}
    for attempt in range(4):
        try:
            raw = http_get(f"{API_BASE}/{OPERATION}", params, retries=1, timeout=60)
            return checked_page(parse_page(raw), page, size)
        except (RuntimeError, TypeError, ValueError, ElementTree.ParseError):
            if attempt < 3:
                time.sleep(2 ** (attempt + 1))
    raise RuntimeError(f"약가기준 API {page}쪽을 수집하지 못했습니다.") from None


def fetch_catalog_page(key: str, page: int, size: int) -> tuple[int, int, list[dict]]:
    try:
        return checked_page(fetch_page(key, page, size, CATALOG_FILTER), page, size)
    except RuntimeError:
        if size < 2 or size % 2:
            raise
    half = size // 2
    first = 2 * page - 1
    returned, count, items = fetch_page(key, first, half, CATALOG_FILTER)
    remaining = count - (page - 1) * size
    if returned != first or remaining <= 0 or len(items) != min(half, remaining):
        raise RuntimeError("약가기준 API 분할 페이지의 건수가 일치하지 않습니다.")
    if remaining > half:
        returned, second_count, tail = fetch_page(key, first + 1, half, CATALOG_FILTER)
        if returned != first + 1 or second_count != count or len(tail) != min(half, remaining - half):
            raise RuntimeError("약가기준 API 분할 페이지의 건수가 일치하지 않습니다.")
        items.extend(tail)
    return page, count, items


def fetch_products(key: str, *, page_size: int = PAGE_SIZE, progress=None) -> list[dict]:
    products, total = [], None
    seen = set()
    decoded = urllib.parse.unquote(key)
    forms = {key, decoded, urllib.parse.quote(decoded, safe=""), urllib.parse.quote_plus(decoded)}
    page = 1
    while total is None or len(products) < total:
        returned, count, items = fetch_catalog_page(key, page, page_size)
        if total is None:
            total = count
        if returned != page or count != total or total <= 0 or len(items) != min(page_size, total - len(products)):
            raise RuntimeError("약가기준 API 페이지 또는 총 건수가 수집 중 변경되었습니다.")
        for item in items:
            validate_product(item)
            source = item.get("source_fields", {})
            values = [*(value for field, value in item.items() if field != "source_fields"), *source, *source.values()]
            if any(secret in value for secret in forms for value in values):
                raise RuntimeError("약가기준 API 품목에 인증정보가 포함되어 있습니다.")
        for item in items:
            code = item["insurance_code"].upper()
            if not code or code in seen:
                raise RuntimeError("약가기준 API에 중복 또는 누락된 보험코드가 있습니다.")
            seen.add(code)
        products.extend(items)
        if progress is not None and (page == 1 or page % 10 == 0):
            progress(len(products), total)
        page += 1
    if len(products) != len(seen) or len(seen) != total:
        raise RuntimeError("약가기준 자료의 고유 보험코드 수와 총 건수가 일치하지 않습니다.")
    products.sort(key=lambda row: tuple(row[field] for field in PRODUCT_FIELDS))
    return products
