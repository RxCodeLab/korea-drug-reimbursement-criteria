from collections import defaultdict
import re
from typing import NamedTuple

from drug_criteria.parsing.material_workbook import CODE, cell_date, cell_text, header_text, open_workbook


HIRA_REFERENCE = {
    "급여품목(인체조직포함)": ("active", "covered"),
    "100분의100미만본인부담품목": ("active", "partial_copayment"),
    "비급여품목(인체조직포함)": ("active", "noncovered"),
    "정액수가": ("active", "fixed_tariff"),
    "급여중지품목": ("suspended", None),
    "삭제 및 삭제예정 품목": ("deleted", None),
}
COMPARE_FIELDS = ("name", "specification", "billing_unit", "amount", "manufacturer", "material", "supplier")


HIRA_SHEETS = {
    '정액수가_품목': ('active','fixed_tariff'),
    '비급여_품목(인체조직포함)': ('active','noncovered'),
    '급여_품목(인체조직포함)': ('active','covered'),
    '100분의100미만본인부담_품목': ('active','partial_copayment'),
    '허가초과_품목': ('active','off_label'),
    '급여중지및급여중지예정_품목': ('suspended',None),
    '삭제및삭제예정_품목': ('deleted','ordinary'),
    '허가초과삭제_품목': ('deleted','off_label'),
}


HISTORICAL_COLUMNS = dict(zip(COMPARE_FIELDS, range(2, 9), strict=True))
MASTER_TITLES = ("품명", "규격", "단위", "상한금액", "제조회사", "재질")


class FutureReference(NamedTuple):
    status: str
    date: str
    scope: str


def normalize_amount(value, *, empty_is_missing=True):
    missing = {"", "-"} if empty_is_missing else {"-"}
    return None if cell_text(value) in missing else value


def master_columns(titles):
    fields = {field: titles.index(label) for field, label in zip(COMPARE_FIELDS[:6], MASTER_TITLES, strict=True)}
    supplier = [i for i, title in enumerate(titles) if title in {"제조·수입업소", "수입(판매)업소"}]
    if not supplier:
        raise ValueError("제조·수입업소 열을 확인할 수 없습니다.")
    fields["supplier"] = supplier[0]
    return fields


def reference_values(row, columns, *, empty_is_missing=False):
    values = {key: row[column] for key, column in columns.items()}
    values["amount"] = normalize_amount(values["amount"], empty_is_missing=empty_is_missing)
    return values


def reference_rows(root, board, day):
    result = defaultdict(list)
    for ordinal in (2, 3, 4):
        path = root / f"{board}_{ordinal}"
        with open_workbook(path) as (book, _):
            for sheet in book:
                status, category = HIRA_REFERENCE[sheet.title]
                if status == "deleted":
                    continue
                rows = iter(sheet.values)
                if tuple(re.sub(r"\s", "", str(value)) for value in next(rows)[:9]) != (
                    "코드", "적용일자", "품명", "규격", "단위", "상한금액", "제조회사", "재질", "수입업소"
                ):
                    raise ValueError("심평원 참조 파일의 열 배치를 확인할 수 없습니다.")
                for row in rows:
                    code = cell_text(row[0])
                    if not CODE.fullmatch(code) or cell_date(row[1]) > day:
                        continue
                    if len(row) < 9:
                        raise ValueError("심평원 참조 행의 열 수가 부족합니다.")
                    fields = reference_values(row, HISTORICAL_COLUMNS)
                    result[code].append(dict(fields, status=status, coverage_category=category))
    return result


def current_reference_rows(root, filenames, day):
    out = defaultdict(list)
    future = defaultdict(list)
    deleted = defaultdict(list)
    hashes = {}
    for filename in filenames:
        with open_workbook(root / filename) as (book, digest):
            hashes[filename] = digest
            for sheet in book:
                status, category = HIRA_SHEETS.get(sheet.title, ("deleted", None)) if "삭제" in sheet.title else HIRA_SHEETS[sheet.title]
                iterator = iter(sheet.values)
                titles = [header_text(v) for v in next(iterator)]
                effective = titles.index('적용일자')
                if status == 'deleted':
                    for row in iterator:
                        code = cell_text(row[0])
                        if CODE.fullmatch(code):
                            deleted[code].append((category, cell_date(row[effective])))
                    continue
                fields = master_columns(titles)
                scope = "off_label" if category == "off_label" else "ordinary"
                rate = titles.index('본인부담률90/100') if '본인부담률90/100' in titles else None
                for row in iterator:
                    code = cell_text(row[0])
                    if not CODE.fullmatch(code):
                        continue
                    date = cell_date(row[effective])
                    if date > day:
                        future[code].append(FutureReference(status, date, scope))
                        continue
                    value = reference_values(row, fields, empty_is_missing=True)
                    out[code].append(dict(value, status=status, category=category,
                                          scope=scope,
                                          effective=date,
                                          rate=90 if rate is not None and row[rate]=='Y' else None))
    return out, future, deleted, hashes


def amendment_rows(file):
    result = defaultdict(list)
    with open_workbook(file) as (book, _):
        for sheet in book:
            for row in sheet.values:
                if CODE.fullmatch(cell_text(row[0])) and row[1]:
                    result[sheet.title, cell_text(row[0]), cell_date(row[8])].append(row)
    return result


def fixed_tariff_rows(file, name_and_value_columns, first_data_row):
    with open_workbook(file) as (book, _):
        output = {}
        for row in book.worksheets[0].iter_rows(min_row=first_data_row, values_only=True):
            code = cell_text(row[0])
            if CODE.fullmatch(code):
                output[code] = {
                    field: cell_date(row[column]) if field == "effective" else row[column]
                    for field, column in name_and_value_columns.items()
                }
        return output
