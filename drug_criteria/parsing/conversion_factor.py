from dataclasses import dataclass
from hashlib import sha256
from io import BytesIO
import re

from pypdf import PdfReader

from drug_criteria.parsing.documents import PARSER_VERSION as DOCUMENT_PARSER_VERSION
from drug_criteria.parsing.documents import ExtractionError, _extract_text_payload, _rhwp_json


PARSER_VERSION = f"conversion-factor-1-{DOCUMENT_PARSER_VERSION}"
HEADER = ("유형별분류", "점수당단가")
PENDING = "별도 고시 예정"
PUNCTUATION = str.maketrans({"․": "·", "ㆍ": "·", "‧": "·", "–": "-", "－": "-", "“": '"', "”": '"'})
VALUE = re.compile(r"([0-9]+(?:\.[0-9]+)?)원")
PDF_ROW = re.compile(r"\s*([0-9]+(?:\.[0-9]+)?)원$")
NOTICE = re.compile(r"고시제(\d{4}-\d+)호")
EFFECTIVE = re.compile(r"이고시는(\d{4})년(\d{1,2})월(\d{1,2})일부터시행")
PRIOR = re.compile(r"내역[\"」]?\((?:보건복지(?:가족)?부)?고시제(\d{4}-\d+)호,(\d{4})\.(\d{1,2})\.(\d{1,2})\.?\)")
PROVISO = re.compile(r"다만[^.]*(?:\.|$)")
RENAME_ARTICLE = ('제2조(「건강보험요양급여비용의내역」의개정)건강보험요양급여비용의내역일부를다음과같이개정한다.'
                  '본문중"보건복지가족부"를"보건복지부"로한다.제3조(')
RENAME_EFFECTIVE = "이고시는발령한날로부터시행"


def compact(text):
    return re.sub(r"\s+", "", text.translate(PUNCTUATION))


@dataclass(frozen=True)
class FactorRow:
    label: str
    value: str | None
    note: str | None
    table: str
    row: int
    page: int | None = None


@dataclass(frozen=True)
class NoticeText:
    notice: str | None
    effective: str | None
    prior: str | None
    prior_issued: str | None = None
    renames_only: bool = False
    provisos: tuple[str, ...] = ()


@dataclass(frozen=True)
class Reading:
    sha256: str
    tables: tuple[tuple[FactorRow, ...], ...]
    text: NoticeText


def checked_bytes(path, expected):
    data = path.read_bytes()
    if sha256(data).hexdigest() != expected:
        raise ValueError(f"첨부 해시가 검토본과 다릅니다 ({path.name}).")
    return data


def cell_value(text):
    token = compact(text)
    if token == compact(PENDING):
        return None, PENDING
    match = VALUE.fullmatch(token)
    if not match:
        raise ValueError(f"알 수 없는 점수당 단가입니다 ({' '.join(text.split())}).")
    return match[1], None


def table_rows(table, name):
    cells = {(cell["row"], cell["col"]): cell for cell in table["cells"]}
    header = tuple(compact(cells[(0, column)]["text"]) if (0, column) in cells else "" for column in (0, 1))
    if header != HEADER:
        return None
    if table["cols"] != 2 or len(cells) != table["rows"] * 2:
        raise ValueError(f"점수당 단가 표의 셀 구조가 다릅니다 ({name}).")
    rows = []
    for number in range(1, table["rows"]):
        label, value = cells[(number, 0)], cells[(number, 1)]
        if any(cell["rowSpan"] != 1 or cell["colSpan"] != 1 or cell.get("nested") for cell in (label, value)):
            raise ValueError(f"점수당 단가 표의 셀 구조가 다릅니다 ({name}:{number + 1}).")
        amount, note = cell_value(value["text"])
        rows.append(FactorRow(" ".join(label["text"].split()), amount, note, name, number + 1))
    return tuple(rows)


def notice_text(text):
    flat = compact(text)
    numbers = NOTICE.findall(flat)
    dates = {f"{year}{int(month):02d}{int(day):02d}" for year, month, day in EFFECTIVE.findall(flat)}
    priors = {(notice, f"{year}{int(month):02d}{int(day):02d}") for notice, year, month, day in PRIOR.findall(flat)}
    if len(dates) > 1 or len(priors) > 1:
        raise ValueError("첨부 본문에서 시행일 또는 종전 고시가 둘 이상 확인됩니다.")
    prior, prior_issued = next(iter(priors), (None, None))
    start = flat.find("이고시는")
    provisos = tuple(PROVISO.findall(flat[start:])) if start >= 0 else ()
    return NoticeText(numbers[0] if numbers else None, next(iter(dates), None), prior, prior_issued,
                      RENAME_ARTICLE in flat and RENAME_EFFECTIVE in flat, provisos)


def hwp_reading(path, expected):
    checked_bytes(path, expected)
    try:
        payload = _rhwp_json(path, "export-tables")
        tables = payload["tables"]
        if payload.get("tableCount") != len(tables):
            raise ExtractionError("rhwp가 보고한 표 건수와 반환한 표 수가 다릅니다")
        text, _ = _extract_text_payload(path)
    except ExtractionError as error:
        raise ValueError(f"HWP 첨부를 읽을 수 없습니다 ({path.name}): {error}") from error
    checked_bytes(path, expected)
    found = tuple(rows for index, table in enumerate(tables)
                  if (rows := table_rows(table, f"table-{index + 1}")) is not None)
    return Reading(expected, found, notice_text(text))


def pdf_reading(path, expected, page=1):
    data = checked_bytes(path, expected)
    try:
        text = PdfReader(BytesIO(data)).pages[page - 1].extract_text() or ""
    except Exception as error:
        raise ValueError(f"PDF 첨부를 읽을 수 없습니다 ({path.name}).") from error
    lines = [line.strip() for line in text.splitlines()]
    starts = [index for index, line in enumerate(lines) if compact(line) == "".join(HEADER)]
    if len(starts) != 1:
        raise ValueError(f"PDF에서 점수당 단가 표 머리행을 하나로 특정할 수 없습니다 ({path.name}).")
    rows, label = [], []
    for line in lines[starts[0] + 1:]:
        if compact(line) == "부칙":
            break
        match = PDF_ROW.search(line)
        label.append(line[:match.start()] if match else line)
        if match:
            rows.append(FactorRow(" ".join(" ".join(label).split()), match[1], None, f"page-{page}",
                                  len(rows) + 2, page))
            label = []
    else:
        raise ValueError(f"PDF 점수당 단가 표의 끝을 찾을 수 없습니다 ({path.name}).")
    if any(label):
        raise ValueError(f"PDF 점수당 단가 표에 값이 없는 행이 있습니다 ({path.name}).")
    return Reading(expected, (tuple(rows),) if rows else (), notice_text(text))


def read_attachment(path, expected, document_format):
    if document_format == "pdf":
        return pdf_reading(path, expected)
    if document_format in {"hwp", "hwpx"}:
        return hwp_reading(path, expected)
    raise ValueError(f"지원하지 않는 첨부 형식입니다 ({document_format}).")
