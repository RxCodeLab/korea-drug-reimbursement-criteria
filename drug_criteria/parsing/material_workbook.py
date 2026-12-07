from contextlib import contextmanager
from datetime import datetime
from hashlib import sha256
from io import BytesIO
import re

from drug_criteria.contracts.coverage_dates import parse_date


CODE = re.compile(r"[A-Z][A-Z0-9]{7,8}")


def cell_text(value):
    return str(value).strip() if value is not None else ""


def cell_date(value):
    date = value.strftime("%Y%m%d") if isinstance(value, datetime) else cell_text(value).replace("-", "")
    parse_date(date)
    return date


@contextmanager
def open_workbook(path, expected_hash=None):
    try:
        import openpyxl
    except ImportError as error:
        raise ValueError("원본 대조에는 requirements-audit.txt의 openpyxl==3.1.5가 필요합니다.") from error
    if openpyxl.__version__ != "3.1.5":
        raise ValueError("원본 대조에는 openpyxl==3.1.5가 필요합니다.")
    data = path.read_bytes()
    digest = sha256(data).hexdigest()
    if expected_hash is not None and digest != expected_hash:
        raise ValueError(f"검토본과 첨부 해시가 다릅니다 ({path.name}).")
    with BytesIO(data) as stream:
        book = openpyxl.load_workbook(stream, read_only=True, data_only=True)
        try:
            yield book, digest
        finally:
            book.close()


def header_text(value):
    return re.sub(r"\s+", "", cell_text(value))
