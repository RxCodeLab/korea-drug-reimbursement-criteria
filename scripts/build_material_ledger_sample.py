import argparse
from collections import Counter
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
import re
import sys

import openpyxl


SOURCE_URL = "https://www.hira.or.kr/rc/drug/insuadtcrtr/bbsView.do?pgmid=HIRAA030069000400&brdScnBltNo=4&brdBltNo="
HASHES = {
    (53054, 2): "6bef1d8f9c23307a9f66316fe7211715365e4f4d076e931c0371eb771eda9105",
    (53054, 4): "8cc6bc584b8aaf78de36d3f1d612133c24737567cc3dd9d608057e004be30685",
    (53054, 5): "55d33365c600823cacf1345c5b96a68a52e8ee7e7ef184db33710a768103b506",
    (53077, 8): "1da0c33ae7a262ca74841e0e64a9b8216d8636dc88b260043249bcbb0ce4bd35",
    (53090, 4): "baf4c806a2adb4ecfeaf4be00d26faf037abb359789c7efad150f63bcc6561d3",
}
EDITIONS = (
    (53054, "2025-245 / 2026-2", "20260102", "20260105", (2, 4, 5)),
    (53077, "2026-28", "20260130", "20260201", (8,)),
    (53090, "2026-50", "20260226", "20260301", (4,)),
)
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
CODE = re.compile(r"[A-Z][A-Z0-9]{7,8}")
IDENTITY = dict(regime="knhi", issuer="mohw", scheme="material", level="product", scope="national")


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


def event(evidence, code, operation, patch, **fields):
    event_id = f"{evidence['edition_id']}:{evidence['attachment']}:{evidence['sheet']}:{evidence['row']}"
    return dict(id=event_id, key={**IDENTITY, "value": code}, operation=operation,
                evidence={**evidence, "column": 1}, patch=patch, **fields)


def baseline_rows(rows, source, counts):
    sheet = source["sheet"]
    _, header = next(rows)
    if header[:3] != ("코드", "최초등재일", "적용일자"):
        raise ValueError(f"Unexpected master layout: {sheet}")
    suspended = sheet == "급여중지및급여중지예정_품목"
    skip = "삭제" in sheet
    category = BASELINE_CATEGORIES.get(sheet)
    if category is None and not suspended and not skip:
        raise ValueError(f"Unexpected master sheet: {sheet}")
    columns = {name: index for index, name in enumerate(header, 1) if name}
    supplier = columns.get("제조·수입업소") or columns.get("수입(판매)업소")
    text_columns = tuple(columns[name] for name in ("품명", "규격", "단위", "제조회사", "재질")) + (supplier,)
    price = columns["상한금액"]
    for number, row in rows:
        if row[0] is None:
            continue
        code = str(row[0]).strip()
        if not CODE.fullmatch(code):
            raise ValueError(f"Unexpected material code: {sheet}:{number}")
        counts[sheet] += 1
        if skip:
            continue
        evidence = {**source, "row": number}
        patch = text_fields(evidence, row, text_columns)
        patch.extend(amount_fields(evidence, row[price - 1], price))
        class_column = columns["중분류"]
        patch.append(observation(evidence, "class_name", str(row[class_column - 1] or "").strip(), class_column))
        if category:
            patch.append(observation(evidence, "coverage_category", category, row=1))
        yield event(evidence, code, "baseline", patch, baseline_suspended=suspended)


def delta_rows(rows, source, counts):
    sheet = source["sheet"]
    annex = int(sheet[2:sheet.index(".")])
    title = next(rows)[1][0]
    _, header = next(rows)
    if title != sheet or (annex != 3 and header != DELTA_HEADER):
        raise ValueError(f"Unexpected annex layout: {sheet}")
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
            raise ValueError(f"Unplaced delta row: {sheet}:{number}")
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
        yield event(evidence, row[0], operation, patch, effective_date=row[8].strftime("%Y%m%d"),
                    effective_evidence={**evidence, "column": 9})


def editions(root):
    for sequence, (board, notice, issued, effective, ordinals) in enumerate(EDITIONS, 1):
        edition_id = f"hira-{board}"
        attachments = []
        events = []
        read_rows = baseline_rows if sequence == 1 else delta_rows
        for ordinal in ordinals:
            original = (root / f"{board}_{ordinal}").read_bytes()
            digest = sha256(original).hexdigest()
            if digest != HASHES[board, ordinal]:
                raise ValueError(f"Unreviewed workbook: {board}/{ordinal}")
            attachments.append(dict(ordinal=ordinal, sha256=digest))
            workbook = openpyxl.load_workbook(BytesIO(original), read_only=True, data_only=True)
            try:
                counts = Counter()
                for sheet in workbook:
                    source = dict(edition_id=edition_id, attachment=ordinal, sha256=digest,
                                  sheet=sheet.title, table=sheet.title)
                    events.extend(read_rows(enumerate(sheet.values, 1), source, counts))
                print(f"{board}/{ordinal} {dict(counts)}", file=sys.stderr)
            finally:
                workbook.close()
        events.sort(key=lambda record: record.get("effective_date", effective))
        input_hash = sha256("".join(item["sha256"] for item in attachments).encode()).hexdigest()
        publisher = "hira" if sequence == 1 else "mohw"
        yield dict(id=edition_id, notice=notice, publisher=publisher, url=SOURCE_URL + str(board),
                   issued_date=issued, effective_date=effective, kind="full" if sequence == 1 else "delta",
                   attachments=attachments, events=events, sequence=sequence, parser_version="materials-proof-1",
                   input_sha256=input_hash)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("originals", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    if openpyxl.__version__ != "3.1.5":
        parser.error("openpyxl 3.1.5 required")
    ledger = dict(schema_version=1, feed_id="mohw:admrul:28658", regime="knhi", scheme="material",
                  scope="2026 pilot listed and suspended product rows", covered_until="20260401",
                  editions=list(editions(args.originals)))
    with args.output.open("w", encoding="utf-8") as output:
        json.dump(ledger, output, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        output.write("\n")


if __name__ == "__main__":
    main()
