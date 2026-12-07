from collections import defaultdict
from dataclasses import dataclass
import re

from drug_criteria.parsing.material_workbook import CODE, cell_date, cell_text, open_workbook


CATEGORIES = {
    **{f"{letter}군": "covered" for letter in "ABCDEFGHIJKLMPT"},
    "100분의 100미만 본인부담품목": "partial_copayment",
    "비급여(치료재료)": "noncovered",
    "비급여(인체조직)": "noncovered",
    "정액수가": "fixed_tariff",
    "100분의 100 정액수가": "full_copayment_fixed_tariff",
}
OTHER_SHEETS = {"본인일부부담", "별도산정불가", "중분류삭제모음"}
SECTIONS = {"급여중지": "suspended", "삭제": "deleted"}
TEXT_COLUMNS = {
    "class_name": 2, "class_code": 3, "name": 4, "specification": 5, "billing_unit": 6,
    "manufacturer": 7, "material": 8, "supplier": 9,
}
HEADERS = ("중분류코드", "품명", "규격", "단위", "제조회사", "재질", "수입(판매)업소")


@dataclass(frozen=True)
class MaterialRow:
    code: str
    status: str
    effective: str
    scheduled_end: bool
    listed: str | None
    locator: dict
    category_row: int
    fields: dict
    scheduled_operation: str = "delete"

    def operative_at(self, day):
        if self.scheduled_end:
            return self.listed is not None and self.listed <= day < self.effective
        return self.status != "deleted" and self.effective <= day

    def cell(self, column, row=None):
        return {**self.locator, "column": column, "row": row or self.locator["row"]}


def material_rows(sheet, source, excluded_codes=frozenset()):
    category = CATEGORIES[sheet.title]
    category_row = None
    status = "active"
    for number, row in enumerate(sheet.iter_rows(max_col=13, values_only=True), 1):
        token = cell_text(row[0])
        if token in SECTIONS and not any(row[1:]):
            status = SECTIONS[token]
            category_row = None
        elif re.sub(r"\s+", "", token) == "코드":
            header = tuple(re.sub(r"\s+", "", cell_text(value)) for value in row)
            if (header[1] not in {"중분류", "중분류명"} or header[2:9] != HEADERS
                    or not header[9].startswith("상한금액") or header[10] not in {"최초등재일", "최초등재일자"}
                    or header[11] != "적용일자"):
                raise ValueError(f"알 수 없는 열 배치 ({sheet.title}:{number})")
            category_row = number
        elif CODE.fullmatch(token) and row[3] and token not in excluded_codes:
            if category_row is None:
                raise ValueError(f"열 제목이 없는 코드행 ({sheet.title}:{number})")
            amount = row[9]
            if type(amount) is not int and cell_text(amount) not in {"", "-"}:
                raise ValueError(f"알 수 없는 금액 ({sheet.title}:{number})")
            fields = {name: cell_text(row[column - 1]) or None for name, column in TEXT_COLUMNS.items()}
            fields.update(
                coverage_category=category, amount=str(amount) if type(amount) is int else None,
                amount_availability="priced" if type(amount) is int else "unreported",
            )
            effective = cell_date(row[11])
            dated_note = re.match(r"^(\d{4}-\d{2}-\d{2})\s+(급여중지|삭제)\s*예정\b", cell_text(row[12]))
            scheduled_end = bool(status == "active" and dated_note and cell_date(dated_note[1]) == effective)
            listed = cell_date(row[10]) if cell_text(row[10]) not in {"", "-"} else None
            yield MaterialRow(token, status, effective, scheduled_end, listed, {**source, "row": number},
                              category_row, fields,
                              "suspension" if scheduled_end and dated_note[2] == "급여중지" else "delete")


def snapshot(path, edition_id, expected_hash, attachment=1, *, excluded_codes=frozenset()):
    by_code = defaultdict(list)
    with open_workbook(path, expected_hash) as (book, digest):
        if set(book.sheetnames) != set(CATEGORIES) | OTHER_SHEETS:
            raise ValueError(f"검토본과 탭 구성이 다릅니다 ({edition_id}).")
        for sheet in book:
            if sheet.title in CATEGORIES:
                locator = dict(edition_id=edition_id, attachment=attachment, sha256=digest,
                               sheet=sheet.title, table=sheet.title)
                for row in material_rows(sheet, locator, excluded_codes):
                    by_code[row.code].append(row)
    return by_code


def field_cell(row, name):
    if name == "coverage_category":
        return row.cell(1, row.category_row)
    return row.cell(TEXT_COLUMNS.get(name, 10))
