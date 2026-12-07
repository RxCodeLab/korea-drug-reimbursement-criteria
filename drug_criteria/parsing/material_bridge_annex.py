from collections import Counter
from datetime import datetime
import re
from typing import TypedDict

from drug_criteria.parsing.material_workbook import CODE, cell_date, cell_text, open_workbook


SIMPLE_FIELDS = dict(name='품명',specification='규격',billing_unit='단위',manufacturer='제조회사',material='재질',supplier='수입(판매)업소',class_name='중분류',class_code='중분류코드')


HEAD_CODE = {'코드','치료재료코드','재료대코드'}
UNSUPPORTED_LAYOUTS = {"fl-55724107"}

def simple(value):
    if isinstance(value,datetime):
        return value.strftime('%Y%m%d')
    return re.sub(r'\s+','',cell_text(value))

def operation(title):
    if '행위료포함' in title: return 'bundled'
    if '중지해제' in title: return 'resume'
    if '급여중지' in title: return 'suspension'
    if '삭제' in title: return 'delete'
    if any(word in title for word in ('조정','제조사','변경','재평가')): return 'change'
    if '비급여' in title: return 'new_noncovered'
    if '100분의100미만' in title: return 'new_partial_copayment'
    if '본인일부부담' in title: return 'new_covered'
    raise ValueError(title)


class BridgeAnnexRow(TypedDict):
    operation: str
    fields: dict[str, str | None]
    effective: str
    code: str
    sheet: str
    row: int


type BridgeWorkbook = tuple[list[BridgeAnnexRow], Counter[str], str]


def parse_bridge_annex(root, filename, expected_hash) -> BridgeWorkbook:
    result = []
    counts = Counter()
    with open_workbook(root / filename, expected_hash) as (book, digest):
        for sheet in book:
            method=operation(simple(sheet.title))
            fields=None
            for n,row in enumerate(sheet.iter_rows(max_col=16,values_only=True),1):
                clean=tuple(map(simple,row))
                counts["rows_seen"] += 1
                if not any(clean):
                    counts["blank_rows"] += 1
                    continue
                if method == "bundled":
                    counts["bundled_rows"] += 1
                    continue
                if filename in UNSUPPORTED_LAYOUTS:
                    counts["unsupported_layout_rows"] += 1
                    continue
                if clean[0] in HEAD_CODE:
                    counts["header_rows"] += 1
                    fields={field:clean.index(val) for field,val in SIMPLE_FIELDS.items() if val in clean}
                    if '중분류명' in clean and 'class_name' not in fields:
                        fields['class_name']=clean.index('중분류명')
                    if '제조·수입업소' in clean and 'supplier' not in fields:
                        fields['supplier']=clean.index('제조·수입업소')
                    fields['amount']=next(i for i,c in enumerate(clean) if '상한금액' in c)
                    fields['effective']=clean.index('적용일자')
                    continue
                if not CODE.fullmatch(clean[0]):
                    counts["uncoded_rows"] += 1
                    continue
                if not fields:
                    raise ValueError(f'{filename} {sheet.title} {n} 열 제목 없음')
                data={key:cell_text(row[col]) or None for key,col in fields.items() if key!='effective'}
                if data['amount']=='-':
                    data['amount']=None
                if not data.get('name'):
                    counts["missing_name_rows"] += 1
                    continue
                raw_date=row[fields['effective']]
                try:
                    effective=cell_date(raw_date)
                except ValueError:
                    counts["invalid_dates"] += 1
                    continue
                result.append(dict(operation=method,fields=data,effective=effective,
                                   code=clean[0],sheet=sheet.title,row=n))
    counts["parsed"] = len(result)
    if counts["rows_seen"] != sum(value for key, value in counts.items() if key != "rows_seen"):
        raise ValueError("증분 워크북 행 집계가 일치하지 않습니다.")
    return result, counts, digest
