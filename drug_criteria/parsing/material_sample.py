from dataclasses import dataclass

from drug_criteria.parsing.material_hira_reference import master_columns
from drug_criteria.parsing.material_workbook import CODE


BASELINE_CATEGORIES = {
    "급여_품목(인체조직포함)": "covered",
    "비급여_품목(인체조직포함)": "noncovered",
    "100분의100미만본인부담_품목": "partial_copayment",
    "정액수가_품목": "fixed_tariff",
    "허가초과_품목": "off_label",
}
DELTA_CATEGORIES = {1: "covered", 2: "noncovered", 4: "partial_copayment"}
DELTA_HEADER = ("코드", "품명", "규격", "단위", "제조회사", "재질", "수입(판매)업소",
                "환율반영\n상한금액", "적용일자", "비고")
TEXT_FIELDS = ("name", "specification", "billing_unit", "manufacturer", "material", "supplier")


@dataclass(frozen=True)
class SampleMaterialRow:
    evidence: dict
    code: str
    operation: str
    assignments: list[dict]
    attributes: dict


def observation(evidence, name, value, column=None, unit=None, row=None):
    locator = {**evidence, "column": column, "row": row or evidence["row"]}
    return dict(name=name, value=value, unit=unit, evidence=locator)


def amount_fields(evidence, value, column):
    if type(value) is int:
        return [observation(evidence, "amount", str(value), column, "KRW"),
                observation(evidence, "amount_availability", "priced", column)]
    if value in (None, "", "-", " "):
        return [observation(evidence, "amount", None, column),
                observation(evidence, "amount_availability", "unreported", column)]
    return [observation(evidence, "amount", None, column),
            observation(evidence, "amount_availability", str(value).strip(), column)]


def text_fields(evidence, row, columns):
    return [observation(evidence, name, str(row[column - 1]).strip(), column)
            for name, column in zip(TEXT_FIELDS, columns, strict=True)
            if row[column - 1] is not None and str(row[column - 1]).strip()]


def baseline_rows(rows, source, counts):
    sheet = source["sheet"]
    _, header = next(rows)
    if header[:3] != ("코드", "최초등재일", "적용일자"):
        raise ValueError(f"검토한 전체판과 열 배치가 다릅니다 ({sheet}).")
    suspended = sheet == "급여중지및급여중지예정_품목"
    skip = "삭제" in sheet
    category = BASELINE_CATEGORIES.get(sheet)
    if category is None and not suspended and not skip:
        raise ValueError(f"검토한 전체판과 탭 구성이 다릅니다 ({sheet}).")
    columns = master_columns(header)
    text_columns = tuple(columns[name] + 1 for name in TEXT_FIELDS)
    price = columns["amount"] + 1
    class_column = header.index("중분류") + 1
    for number, row in rows:
        if row[0] is None:
            continue
        code = str(row[0]).strip()
        if not CODE.fullmatch(code):
            raise ValueError(f"치료재료 코드 형식을 확인할 수 없습니다 ({sheet}:{number}).")
        counts[sheet] += 1
        if skip:
            continue
        evidence = {**source, "row": number}
        patch = text_fields(evidence, row, text_columns)
        patch.extend(amount_fields(evidence, row[price - 1], price))
        patch.append(observation(evidence, "class_name", str(row[class_column - 1] or "").strip(), class_column))
        if category:
            patch.append(observation(evidence, "coverage_category", category, row=1))
        yield SampleMaterialRow(evidence, code, "baseline", patch, {"baseline_suspended": suspended})


def delta_rows(rows, source, counts):
    sheet = source["sheet"]
    annex = int(sheet[2:sheet.index(".")])
    title = next(rows)[1][0]
    _, header = next(rows)
    if title != sheet or (annex != 3 and header != DELTA_HEADER):
        raise ValueError(f"검토한 별지와 열 배치가 다릅니다 ({sheet}).")
    february = source["edition_id"] == "hira-53077"
    operation = {1: "new", 2: "new", 4: "new", 5: "change", 6: "delete" if february else "resume",
                 7: "change" if february else "delete", 8: "change"}.get(annex)
    heading = None
    for number, row in rows:
        if not row[1]:
            if row[0]:
                heading = (number, str(row[0]).strip())
            continue
        counts[sheet] += 1
        if annex == 3:
            continue
        if not CODE.fullmatch(str(row[0])) or heading is None:
            raise ValueError(f"증분 행의 코드 또는 중분류를 확인할 수 없습니다 ({sheet}:{number}).")
        evidence = {**source, "row": number}
        patch = []
        if operation in {"new", "resume"} or annex == (7 if february else 8):
            patch.extend(text_fields(evidence, row, range(2, 8)))
        if operation in {"new", "resume"} or annex == 5:
            patch.extend(amount_fields(evidence, row[7], 8))
        if operation in {"new", "resume"}:
            category = DELTA_CATEGORIES.get(annex, "covered")
            patch.append(observation(evidence, "coverage_category", category, row=1))
            patch.append(observation(evidence, "class_name", heading[1], 1, row=heading[0]))
        elif annex == 5 and "→" in heading[1]:
            patch.append(observation(evidence, "class_name", heading[1].split("→", 1)[1].strip(),
                                     1, row=heading[0]))
        if operation == "new" and row[9]:
            patch.append(observation(evidence, "listing_note", str(row[9]).strip(), 10))
        yield SampleMaterialRow(evidence, row[0], operation, patch, {
            "effective_date": row[8].strftime("%Y%m%d"),
            "effective_evidence": {**evidence, "column": 9},
        })
