from datetime import date
from hashlib import sha256
from io import BytesIO
from pathlib import Path
import re
from collections import defaultdict
import unicodedata
from warnings import catch_warnings, filterwarnings
from zipfile import ZipFile

from drug_criteria.parsing.adjacent import annex_tables
from drug_criteria.parsing.documents import ExtractionError, _rhwp_json


PARSER_VERSION = "drug-price-2"
ANNEX_NUMBER = re.compile(r"별지\s*(\d+)(?!\d)")
ANNEX_HEADING = re.compile(r"^\s*[<\[〈【]?\s*별지\s*(\d+)(?!\d)\s*[.>\]〉】:]?")
ANNEX_ACTION = re.compile(r"(신설|신규|추가|변경|조정|삭제)(?:\s*(?:목록(?:표)?|약제|품목))?\s*[>\]〉】]?\s*$")
PRICE_STATUS = {"산정불가": "not_billable", "급여": "listed_no_price", "비급여": "not_covered",
                "급여정지": "suspended", "급여중지": "suspended"}
CODE = re.compile(r"[A-Z0-9][0-9]{8}")
DATE = re.compile(r"(?<!\d)(20\d{2}|\d{2})[.\-/년]\s*(\d{1,2})[.\-/월]\s*(\d{1,2})(?!\d)")
HEADER_NAMES = {
    "code": {"제품코드", "보험코드", "약제코드", "품목코드", "청구코드"},
    "name": {"제품명", "품목명", "약제명"},
    "price": {"상한금액", "상한금액원", "상한가", "변경후상한금액", "조정후상한금액", "조정후", "고시가", "급여기준"},
    "date": {"시행일", "시행일자", "적용일", "적용일자", "변경시행일", "해제일"},
}


def label(value):
    return re.sub(r"[\s()]", "", unicodedata.normalize("NFKC", str(value or "")))


def integer(value):
    if type(value) is int:
        return str(value)
    if isinstance(value, float):
        return str(int(value)) if value.is_integer() else ""
    return str(value or "").strip()


def dates(value):
    if isinstance(value, date):
        return [value.strftime("%Y%m%d")]
    result = []
    text = str(value or "").strip()
    digits = re.fullmatch(r"20\d{6}", text)
    if digits:
        try:
            return [date.fromisoformat(text).strftime("%Y%m%d")]
        except ValueError:
            return []
    for match in DATE.finditer(text):
        year, month, day = map(int, match.groups())
        try:
            result.append(date(year if year >= 2000 else year + 2000, month, day).strftime("%Y%m%d"))
        except ValueError:
            continue
    return list(dict.fromkeys(result))


def header_fields(row):
    selected = {}
    for col, value in enumerate(row):
        normalized = label(value)
        for field, names in HEADER_NAMES.items():
            if normalized in names and field not in selected:
                selected[field] = col
    return selected


def price_row(cells, columns, action):
    def value(field):
        column = columns.get(field)
        return cells[column] if column is not None and column < len(cells) else None

    code = integer(value("code")).upper()
    title = str(value("name") or "").strip()
    amount = str(value("price") if value("price") is not None else "").strip().replace(",", "").removesuffix("원").strip()
    if not code and not title:
        return None, {}
    if not CODE.fullmatch(code):
        if (code and title and amount) or (code and title and value("date")):
            return "invalid_product_code", {"product_code": code}
        return None, {}
    price = None
    price_status = PRICE_STATUS.get(label(amount))
    if re.fullmatch(r"[0-9]+(?:\.[0-9]+)?", amount):
        price = float(amount) if "." in amount else int(amount)
        if isinstance(price, float) and not (price < float("inf")):
            price = None
        if price is not None:
            price_status = "priced"
    if not title or (action != "삭제" and price_status is None):
        return "invalid_price_row", {"product_code": code}
    info = {"product_code": code, "title": title, "action": action,
            "ceiling_krw": price if action != "삭제" else None,
            "price_status": "deleted" if action == "삭제" else price_status,
            "columns": {field: col + 1 for field, col in columns.items()}}
    if action == "삭제" and price is not None:
        info["grace_ceiling_krw"] = price
    return None, info


def parse_sheet(sheet, default_date):
    heading = sheet.title
    normalized = label(heading)
    if any(word in normalized for word in ("비교", "대비", "참고", "변경내역", "내용요약")):
        return
    columns = {}
    for number, cells in enumerate(sheet.values, 1):
        if number <= 12 and not columns:
            if number <= 4:
                heading += " " + " ".join(str(value) for value in cells[:4] if value)
            fields = header_fields(cells)
            if {"code", "name"} <= fields.keys():
                columns = fields
                heading_label = label(heading)
                if "삭제품목의변경" in heading_label or "기삭제변경" in heading_label:
                    yield 0, "unsupported_price_action", {}
                    return
                action = ("삭제" if "삭제" in heading_label else "신설" if "신설" in normalized or "신규" in normalized
                          else "변경")
                sheet_dates = dates(sheet.title) or dates(heading)
                if "붙임" in normalized and "date" not in fields:
                    yield 0, "missing_adjustment_date_column", {}
                    return
            continue
        if not columns:
            yield 0, "unrecognized_sheet_header", {}
            return

        def value(field):
            col = columns.get(field)
            return cells[col] if col is not None and col < len(cells) else None

        raw_date = value("date")
        reason, info = price_row(cells, columns, action)
        if reason:
            yield number, reason, info
            continue
        if not info:
            continue
        row_dates = dates(raw_date)
        if (raw_date not in (None, "") and len(row_dates) != 1) or (
            len(sheet_dates) > 1 and "~" not in sheet.title and "∼" not in sheet.title and not row_dates
        ):
            yield number, "ambiguous_effective_date", {"product_code": info["product_code"]}
            continue
        valid_from = row_dates[0] if row_dates else sheet_dates[0] if sheet_dates else default_date
        info.update(valid_from=valid_from, date_source="row" if row_dates else "sheet" if sheet_dates else "notice")
        if action == "삭제" and len(sheet_dates) == 2 and sheet_dates[1] >= valid_from:
            info["grace_until"] = sheet_dates[1]
        else:
            info.pop("grace_ceiling_krw", None)
        yield number, None, info
    if not columns:
        yield 0, "unrecognized_sheet_header", {}


def workbook_streams(path, fmt):
    if fmt == "xlsx":
        with path.open("rb") as stream:
            yield stream, {}
        return
    with ZipFile(path) as archive:
        for member in archive.infolist():
            if Path(member.filename).suffix.lower() != ".xlsx" or member.filename.startswith("__MACOSX/"):
                continue
            if member.file_size > 64 * 1024 * 1024:
                raise ValueError("압축 첨부 내 통합 문서가 용량 제한을 초과했습니다")
            data = archive.read(member)
            with BytesIO(data) as stream:
                yield stream, {"member": member.filename, "member_sha256": sha256(data).hexdigest()}


def parse_workbook(stream, effective):
    try:
        from openpyxl import load_workbook
    except ImportError as exc:
        raise RuntimeError("약제 상한금액표를 읽으려면 openpyxl을 설치해야 합니다") from exc
    with catch_warnings():
        filterwarnings("ignore", message="Print area cannot be set to Defined name:.*", module="openpyxl.reader.workbook")
        workbook = load_workbook(stream, read_only=True, data_only=True)
    try:
        for sheet in workbook:
            yield sheet.title, list(parse_sheet(sheet, effective))
    finally:
        workbook.close()


def supplement_dates(supplement, annex):
    parts = re.split(r"(?=제\s*\d+\s*조\s*\()|(?<=일)(?=\d+\.\s*별지)|(?<=[다.])(?=\d+\.\s*별지)",
                     supplement)
    effective, grace = set(), set()
    for part in parts:
        for match in ANNEX_NUMBER.finditer(part):
            if match[1] != annex:
                continue
            clause = ANNEX_NUMBER.split(part[match.end():], maxsplit=1)[0]
            if "까지" in clause and "경과조치" in part and "삭제" in part:
                grace.update(dates(clause))
            elif "부터 시행" in clause or ":" in clause:
                effective.update(dates(clause))
    return effective, grace


def table_rows(table):
    rows = defaultdict(dict)
    for cell in table["cells"]:
        rows[cell["row"]][cell["col"]] = cell
    return rows


def document_columns(rows):
    for number in sorted(rows):
        if number > 4:
            break
        cells = rows[number]
        values = [cells[col]["text"] if col in cells else "" for col in range(max(cells) + 1)]
        columns = header_fields(values)
        if "name" not in columns:
            continue
        name = columns["name"]
        if "code" not in columns and cells[name]["colSpan"] == 2:
            columns.update(code=name, name=name + 1)
        if "code" not in columns:
            continue
        below = rows.get(number + 1, {})
        new_price = [col for col, cell in below.items() if label(cell["text"]) in {"조정후", "변경후"}]
        if len(new_price) == 1:
            columns["price"] = new_price[0]
            number += 1
        return number, columns
    return None, {}


def parse_document(path, fmt, original_name, effective, supplement):
    tables = annex_tables(path, fmt)
    if not tables:
        return
    matches = _rhwp_json(path, "search", "별지")
    if matches["truncated"]:
        raise ExtractionError("별지 제목 검색 결과가 잘렸습니다")
    headings = defaultdict(dict)
    for match in matches["matches"]:
        title = match["text"].strip()
        if ANNEX_HEADING.match(title) and not re.search(r"별지\s*\d+\s*(?:에|는|의|기재)", title):
            headings[match["section"]][match["paragraph"]] = title

    for table in tables:
        rows = table_rows(table)
        header, columns = document_columns(rows)
        if header is None:
            continue
        prior = headings[table["section"]]
        positions = [index for index in prior if index <= table["paragraph"]]
        title = prior[max(positions)] if positions else original_name.rsplit(".", 1)[0]
        annex = ANNEX_HEADING.match(title)
        action_match = ANNEX_ACTION.search(title)
        if not annex or not action_match or "기삭제" in label(title) or "이미삭제" in label(title):
            yield f"표 {table['index']}", "unverified_price_annex", {}
            continue
        action = {"신규": "신설", "추가": "신설", "조정": "변경"}.get(action_match[1], action_match[1])
        annex_dates, grace_dates = supplement_dates(supplement, annex[1])
        location = f"별지 {annex[1]} 표 {table['index']}"
        if len(annex_dates) > 1 or len(grace_dates) > 1 or ("price" not in columns and action != "삭제"):
            yield location, "unverified_price_annex", {}
            continue
        for number in sorted(rows):
            if number <= header:
                continue
            cells = rows[number]
            values = [cells[col]["text"] if col in cells else "" for col in range(table["cols"])]
            if not CODE.fullmatch(integer(values[columns["code"]]).upper()):
                continue
            reason, info = price_row(values, columns, action)
            position = f"{location} 행 {number + 1}"
            if reason:
                yield position, reason, info
                continue
            raw_date = values[columns["date"]] if "date" in columns else ""
            row_dates = dates(raw_date)
            if raw_date.strip() and len(row_dates) != 1:
                yield position, "ambiguous_effective_date", {"product_code": info["product_code"]}
                continue
            valid_from = row_dates[0] if row_dates else next(iter(annex_dates), effective)
            info.update(valid_from=valid_from, date_source="row" if row_dates else "supplement" if annex_dates else "notice")
            grace_until = next(iter(grace_dates), "")
            if action == "삭제" and grace_until >= valid_from:
                info["grace_until"] = grace_until
            else:
                info.pop("grace_ceiling_krw", None)
            yield position, None, info
