from collections import defaultdict
from dataclasses import dataclass

from drug_criteria.parsing.material_workbook import CODE, cell_date, cell_text, open_workbook


@dataclass(frozen=True)
class PriceAdjustment:
    date: str
    value: str
    value_proof: dict
    date_proof: dict


def read_price_adjustments(path, digest, edition_id):
    prices = defaultdict(list)
    with open_workbook(path, digest) as (book, _):
        sheet = book["별지9.환율연동조정"]
        rows = enumerate(sheet.iter_rows(min_row=2, max_col=9, values_only=True), 2)
        _, header = next(rows)
        if (header[0], header[7], header[8]) != ("코드", "상한금액(V.A.T 포함)", "적용일자"):
            raise ValueError("환율연동 별지의 열 배치를 확인할 수 없습니다.")
        for number, row in rows:
            code = cell_text(row[0])
            if CODE.fullmatch(code):
                if type(row[7]) is not int:
                    raise ValueError(f"환율연동 별지 금액을 확인할 수 없습니다 ({number}).")
                locator = dict(edition_id=edition_id, attachment=2, sha256=digest,
                               sheet=sheet.title, table=sheet.title, row=number)
                prices[code].append(PriceAdjustment(cell_date(row[8]), str(row[7]),
                                                    {**locator, "column": 8}, {**locator, "column": 9}))
    return prices
