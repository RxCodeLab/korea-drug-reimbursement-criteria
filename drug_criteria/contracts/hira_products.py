import re
from datetime import date
from functools import lru_cache


API_BASE = "https://apis.data.go.kr/B551182/dgamtCrtrInfoService1.2"
OPERATION = "getDgamtList"
SOURCE_PAGE = "https://www.data.go.kr/data/15054445/openapi.do"
SOURCE_CREDIT = "건강보험심사평가원 / 공공데이터포털 (공공누리 제1유형)"
PRODUCTS_FILE = "hira_products.json"
PROVENANCE_FILE = "hira_products.manifest.json"
PRODUCT_INDEX_FILE = "search-products.json"
PRODUCT_FIELDS = (
    "insurance_code", "name", "manufacturer", "ingredient_code", "coverage",
    "ceiling_price", "effective_date", "prescription", "unit",
)
API_FIELDS = ("mdsCd", "itmNm", "mnfEntpNm", "gnlNmCd", "payTpNm", "mxCprc", "adtStaDd", "spcGnlTpNm", "unit")

PRODUCT_GZIP_LIMIT = 300_000
PRODUCT_SHARD_ROOT = "search-products"
PRODUCT_NAME_BUCKETS = 512
PRODUCT_CARD_PREVIEW = 3
CATALOGUE_TRANSPORT = {"itmNm": "_"}
CATALOGUE_BASELINE_COUNT = 94_433
CATALOGUE_SCHEMA_VERSION = 3
EDI_PATTERN = r"[0-9]{9}|[A-Z][0-9]{8}|[0-9]{8}[A-Z]"
_EDI = re.compile(rf"(?:{EDI_PATTERN})\Z")
_COVERAGE = {"급여", "비급여", "임의불가", "산정불가", "보훈급여", "급여정지", "미생산", "삭제"}


def insurance_code(value):
    return bool(_EDI.fullmatch(value.upper()))


@lru_cache(maxsize=8192)
def valid_product_date(value):
    if not re.fullmatch(r"[0-9]{8}", value):
        return False
    try:
        date.fromisoformat(value)
    except ValueError:
        return False
    return True


def validate_product(row):
    if not isinstance(row, dict) or not set(PRODUCT_FIELDS) <= row.keys() <= set(PRODUCT_FIELDS) | {"class_no", "source_fields"}:
        raise ValueError("약가기준 품목 필드가 일치하지 않습니다.")
    source = row.get("source_fields", {})
    if (not isinstance(source, dict) or any(not isinstance(key, str) or not isinstance(value, str)
                                           for key, value in source.items())
            or any(not isinstance(value, str) for key, value in row.items() if key != "source_fields")
            or not insurance_code(row["insurance_code"]) or not row["name"].strip()
            or row["coverage"] not in _COVERAGE
            or (row["prescription"] not in {"전문", "일반"}
                and (row["prescription"] != "" or row["coverage"] not in {"삭제", "비급여"}))
            or (row["coverage"] == "급여"
                and any(not row[field].strip() for field in ("manufacturer", "ingredient_code", "unit")))
            or not valid_product_date(row["effective_date"])
            or (not re.fullmatch(r"[0-9]+", row["ceiling_price"])
                and (row["coverage"], row["ceiling_price"]) != ("삭제", ""))):
        raise ValueError("약가기준 필수 품목 값이 올바르지 않습니다.")


def drug_class_no(value):
    number = str(value or "").strip().lstrip("0")
    return number if re.fullmatch(r"[0-9]{3}", number) else ""


def validate_product_source(row):
    source = row.get("source_fields")
    if not source or any(row[field] != source.get(raw_field, "").strip()
                         for field, raw_field in zip(PRODUCT_FIELDS, API_FIELDS, strict=True)):
        raise ValueError("약가기준 품목 값이 API 원본과 일치하지 않습니다.")
    if row.get("class_no", "") != source.get("meftDivNo", "").strip():
        raise ValueError("약가기준 품목 분류번호가 API 원본과 일치하지 않습니다.")
    has_class = bool(drug_class_no(row.get("class_no")))
    if row["coverage"] == "급여" and not has_class:
        raise ValueError("급여 품목에 약효분류번호가 없습니다.")
    return has_class


def validate_catalogue_count(count, previous_count):
    if (type(count) is not int or type(previous_count) is not int or count <= 0
            or previous_count < 0 or 100 * count < 98 * previous_count):
        raise ValueError("약가기준 전체 품목 수가 직전 기준보다 2% 넘게 감소했습니다.")


def catalogue_blob(digest, *, compressed=True):
    if not isinstance(digest, str) or not re.fullmatch(r"[a-f0-9]{64}", digest):
        raise ValueError("약가기준 수집 자료의 SHA-256 형식이 올바르지 않습니다.")
    return f"hira_products/{digest}.json" + (".gz" if compressed else "")


def product_route(key, code=""):
    if code:
        if len(code) == 9 and code.isascii() and code.isalnum():
            return f"codes/{code[:3]}"
        return ""
    if not key:
        return ""
    gram = key[:2].ljust(2, "\0")
    return f"names/{(ord(gram[0]) * 65599 + ord(gram[1])) % PRODUCT_NAME_BUCKETS}"


def product_shard_path(shard):
    return f"{PRODUCT_SHARD_ROOT}/{shard}.json"

