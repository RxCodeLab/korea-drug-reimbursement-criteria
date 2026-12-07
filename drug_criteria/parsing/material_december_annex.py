from collections import Counter, defaultdict
import re

from drug_criteria.parsing.material_hira_reference import normalize_amount
from drug_criteria.parsing.material_workbook import CODE, cell_date, cell_text, header_text, open_workbook


HEADER = ('코드','품명','규격','단위','제조회사','재질','수입(판매)업소')


def parse_annex(path, rules, *, expected_hash=None):
    codes = defaultdict(list)
    counts = defaultdict(Counter)
    with open_workbook(path, expected_hash) as (book, digest):
        for sheet in book:
            number = int(re.match(r'별지\s?(\d+)',sheet.title)[1])
            if number not in rules:
                if '행위료포함' not in header_text(sheet.title):
                    raise ValueError(sheet.title)
                continue
            operation, category = rules[number]
            header = False
            for index,row in enumerate(sheet.iter_rows(max_col=10,values_only=True),1):
                code = cell_text(row[0])
                if tuple(map(header_text,row[:7])) == HEADER:
                    if header_text(row[8]) != '적용일자' or not header_text(row[7]).endswith('상한금액'):
                        raise ValueError((sheet.title,index))
                    header = True
                    continue
                if not CODE.fullmatch(code):
                    if header and code and row[1]:
                        counts[number]['unrecognized_code_row'] += 1
                    continue
                if not header:
                    raise ValueError((sheet.title,index))
                effective = cell_date(row[8])
                if path.name == "mohw-1492730-3" and not re.search(r'80%\s*→\s*90%',cell_text(row[9])):
                    raise ValueError((path.name, sheet.title, index))
                fields = dict(zip(('name','specification','billing_unit','manufacturer','material','supplier','amount'),
                                  row[1:7]+(normalize_amount(row[7]),),strict=True))
                codes[code].append(dict(fields, operation=operation, effective=effective,
                                        category=category, rate=90 if path.name == "mohw-1492730-3" else None,
                                        sheet=sheet.title, annex=number, row=index))
    return codes, counts, digest
