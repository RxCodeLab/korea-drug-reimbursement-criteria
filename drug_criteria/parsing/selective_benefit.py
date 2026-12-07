from dataclasses import dataclass
import io
from pathlib import Path
import re
import subprocess
import tempfile
from xml.etree import ElementTree
import zipfile

from drug_criteria.parsing.conversion_factor import PUNCTUATION, checked_bytes, compact
from drug_criteria.parsing.documents import PARSER_VERSION as DOCUMENT_PARSER_VERSION
from drug_criteria.parsing.documents import ExtractionError, _extract_text_payload, _rhwp_executable, _rhwp_json


PARSER_VERSION = f"selective-benefit-2-{DOCUMENT_PARSER_VERSION}"
HWPX_HEAD = "{http://www.hancom.co.kr/hwpml/2011/head}"
HWPX_PARAGRAPH = "{http://www.hancom.co.kr/hwpml/2011/paragraph}"
FOOTNOTE = re.compile(r"주\d*\)|\*+")
TRAILING_NOTE = re.compile(r"\s*주\s*\d+\)\s*$")
HEADER_FIELDS = {
    "항목": "item", "분류(장,절)": "classification", "분류": "classification", "분류번호": "code",
    "중분류코드": "code", "분류명": "code_name", "중분류명": "code_name", "본인부담률": "copay",
    "본인부담률(액)": "copay", "적용일": "applied_from", "시행일": "applied_from",
    "급여중지적용일": "suspended_from", "비급여적용일": "non_benefit_from", "평가주기": "evaluation_cycle",
    "평가완료차수": "evaluation_round", "최초시행일": "first_designated", "비고": "note",
    "급여적용시상대가치점수": "prior_points", "급여적용시상대가치점수/상한금액": "prior_points_or_price",
    "급여적용시상한금액": "prior_price", "주성분코드": "ingredient_code", "주성분명": "ingredient_name",
}
SUBHEADERS = (("(장)", "(절)"), ("(편)", "(부)"))
DELETED_ROW = "<삭제>"
DELETED_NOTE = "삭제"
OLD_PROCEDURE = ("classification", "code", "item", "copay", "applied_from", "evaluation_cycle", "note")
OLD_MATERIAL = ("item", "copay", "applied_from", "evaluation_cycle", "note")
OLD_DRUG = ("ingredient_code", "ingredient_name", "copay", "note")
NEW_PROCEDURE = ("item", "classification", "code", "code_name", "copay", "applied_from", "evaluation_cycle",
                 "evaluation_round", "first_designated", "note")
NEW_MATERIAL = ("item", "code", "code_name", "copay", "applied_from", "evaluation_cycle", "evaluation_round",
                "first_designated", "note")
STOP_PROCEDURE = ("item", "classification", "code", "code_name", "suspended_from", "evaluation_round",
                  "first_designated", "note")
STOP_MATERIAL = ("item", "code", "code_name", "suspended_from", "evaluation_round", "first_designated", "note")
EXIT_PROCEDURE = ("item", "classification", "code", "code_name", "non_benefit_from", "prior_points",
                  "evaluation_round", "first_designated", "note")
EXIT_MIXED = ("item", "classification", "code", "code_name", "non_benefit_from", "prior_points_or_price",
              "evaluation_round", "first_designated", "note")
EXIT_MATERIAL = ("item", "code", "code_name", "non_benefit_from", "prior_price", "evaluation_round",
                 "first_designated", "note")
OLD_SEQUENCE = (
    ("selective", "1. 행위", OLD_PROCEDURE, False), ("selective", "2. 행위 및 치료재료", OLD_PROCEDURE, False),
    ("selective", "3. 치료재료", OLD_MATERIAL, False), ("drug", "4. 약제", OLD_DRUG, False),
)
NEW_SEQUENCE = (
    ("selective", "1. 선별급여 가. 행위", NEW_PROCEDURE, False),
    ("selective", "1. 선별급여 나. 행위 및 치료재료", NEW_PROCEDURE, True),
    ("selective", "1. 선별급여 다. 치료재료", NEW_MATERIAL, False),
    ("suspended", "2. 급여중지 가. 행위", STOP_PROCEDURE, False),
    ("suspended", "2. 급여중지 나. 행위 및 치료재료", STOP_PROCEDURE, True),
    ("suspended", "2. 급여중지 다. 치료재료", STOP_MATERIAL, False),
)
EXIT_SEQUENCE = (
    ("non_benefit", "3. 비급여 전환 가. 행위", EXIT_PROCEDURE, True),
    ("non_benefit", "3. 비급여 전환 나. 행위 및 치료재료", EXIT_MIXED, True),
    ("non_benefit", "3. 비급여 전환 다. 치료재료", EXIT_MATERIAL, False),
)
LAYOUTS = {
    "annex2_2018": (OLD_SEQUENCE,),
    "annex2_2021": (NEW_SEQUENCE, NEW_SEQUENCE + EXIT_SEQUENCE),
    "annex2_2_2026": ((("selective", "1. 선별급여 가. 행위", NEW_PROCEDURE, False),),
                      (("selective", "1. 선별급여 가. 행위", NEW_PROCEDURE, True),)),
}
WINDOWS = {
    "full_annex2_2018": ("annex2_2018", 3, 3, 7, 8),
    "full_annex2_2026": ("annex2_2021", 4, 4, 13, 14),
    "full_annex2_2_2026": ("annex2_2_2026", 4, 13, 14, 14),
}
PROCEDURE_CODE = re.compile(r"[가-힣]{1,2}-?\d{1,4}[0-9가-힣()\-]*")
MATERIAL_CODE = re.compile(r"\d{6}")
NOTATION_HYPHEN = re.compile(r"(?<!\d)-|-(?!\d)")
CODE_START = re.compile(r"(?!주\d*$)[가-힣]{1,2}-?\d|\d{6}$")
NOTE_CODE = re.compile(r"주\d*")
RATE_TEXT = re.compile(r"\d{2,3}%?(?:/?\d{2,3}%?)*%")
RATE_PENDING = "추후결정"
DATE = re.compile(r"(\d{4})[-.](\d{1,2})[-.](\d{1,2})\.?")


@dataclass(frozen=True)
class Cell:
    text: str
    row: int
    column: int


@dataclass(frozen=True)
class ListRow:
    scope: str
    group: str
    table: str
    row: int
    level: str
    code: str
    printed_code: str
    item: str
    fields: tuple
    item_text: str | None = None


@dataclass(frozen=True)
class ListTable:
    scope: str
    group: str
    table: str
    header_rows: int
    rows: tuple


def header_text(text):
    return FOOTNOTE.sub("", compact(text))


def normalized_code(text):
    return NOTATION_HYPHEN.sub("", compact(text))


def printed_codes(text):
    parts = []
    for piece in text.split("/"):
        for line in piece.splitlines():
            token = compact(line)
            if not token:
                continue
            if parts and not CODE_START.match(token):
                parts[-1] += token
            else:
                parts.append(token)
    return parts


def code_level(code):
    if MATERIAL_CODE.fullmatch(code):
        return "material_class"
    if PROCEDURE_CODE.fullmatch(code) and not NOTE_CODE.match(code):
        return "procedure"
    return None


def rates(text):
    token = FOOTNOTE.sub("", compact(text))
    if not token:
        return (), None
    if token == RATE_PENDING:
        return (), RATE_PENDING
    values = re.findall(r"\d{2,3}", token) if RATE_TEXT.fullmatch(token) else []
    if not values or len(set(values)) != len(values) or any(int(value) > 100 for value in values):
        raise ValueError(f"알 수 없는 본인부담률입니다 ({' '.join(text.split())}).")
    return tuple(values), None


def date_value(text):
    token = compact(text)
    if not token:
        return None
    match = DATE.fullmatch(token)
    if not match:
        raise ValueError(f"알 수 없는 날짜입니다 ({' '.join(text.split())}).")
    return f"{match[1]}{int(match[2]):02d}{int(match[3]):02d}"


def plain(text):
    return " ".join(text.translate(PUNCTUATION).split())


def header(table):
    cells = [cell for cell in table["cells"] if cell["row"] == 0]
    names = []
    for cell in sorted(cells, key=lambda item: item["col"]):
        name = HEADER_FIELDS.get(header_text(cell["text"]))
        if name is None:
            return None, None
        names.append((name, cell["col"], cell["colSpan"]))
    sub = tuple(compact(cell["text"]) for cell in sorted(table["cells"], key=lambda item: item["col"])
                if cell["row"] == 1)
    return tuple(names), sub in SUBHEADERS


def signature(table):
    names, sub = header(table)
    return (tuple(name for name, _, _ in names), sub) if names is not None else None


def cover_map(table, name):
    cover = {}
    for cell in table["cells"]:
        if cell.get("nested"):
            raise ValueError(f"선별급여 목록 표에 중첩 표가 있습니다 ({name}).")
        for row in range(cell["row"], cell["row"] + cell["rowSpan"]):
            for column in range(cell["col"], cell["col"] + cell["colSpan"]):
                if (row, column) in cover:
                    raise ValueError(f"선별급여 목록 표의 셀이 겹칩니다 ({name}).")
                cover[(row, column)] = cell
    if len(cover) != table["rows"] * table["cols"]:
        raise ValueError(f"선별급여 목록 표에 빈 격자가 있습니다 ({name}).")
    return cover


ELISION = {"⦙", "⋮", "…", "···"}


def footnote_row(table, row):
    starts = [cell for cell in table["cells"] if cell["row"] == row]
    return (len(starts) == 1 and starts[0]["colSpan"] == table["cols"]
            and compact(starts[0]["text"]).startswith("주"))


def elision_row(table, row):
    starts = [cell for cell in table["cells"] if cell["row"] == row]
    return len(starts) == 1 and starts[0]["colSpan"] == table["cols"] and compact(starts[0]["text"]) in ELISION


def table_rows(table, scope, group, name, elided=False):
    names, sub = header(table)
    cover = cover_map(table, name)
    first = 2 if sub else 1
    columns = {}
    for field, column, span in names:
        if field == "classification":
            columns["chapter"] = column
            if span == 2:
                columns["section"] = column + 1
        else:
            columns[field] = column
    rows = []
    for number in range(first, table["rows"]):
        if footnote_row(table, number) or (elided and elision_row(table, number)):
            continue
        own = [cell for cell in table["cells"] if cell["row"] == number]
        if not any(compact(cell["text"]) for cell in own):
            continue
        fields = {}
        for field, column in columns.items():
            cell = cover[(number, column)]
            fields[field] = Cell(cell["text"], cell["row"] + 1, cell["col"] + 1)
        for field in ("item", "evaluation_cycle"):
            if field in fields:
                fields[field] = Cell(TRAILING_NOTE.sub("", fields[field].text), fields[field].row, fields[field].column)
        if scope == "drug":
            raise ValueError(f"약제 목록에 행이 있습니다 ({name}:{number + 1}).")
        if "note" in fields and compact(fields["note"].text) == DELETED_NOTE:
            continue
        if "code" in fields:
            source = cover[(number, columns["code"])]
            if compact(source["text"]) == DELETED_ROW:
                continue
            if source["row"] != number or source["rowSpan"] != 1 or not compact(source["text"]):
                raise ValueError(f"분류번호가 없는 목록 행입니다 ({name}:{number + 1}).")
            keys = []
            for part in printed_codes(source["text"]):
                code = normalized_code(part)
                level = code_level(code)
                if level is None:
                    raise ValueError(f"알 수 없는 분류번호입니다 ({name}:{number + 1}: {part}).")
                keys.append((level, code, part))
            lines = [line for line in fields["item"].text.splitlines() if compact(line)]
            if len(keys) > 1 and len(lines) == len(keys):
                items = [(compact(line), plain(line)) for line in lines]
            else:
                items = [(compact(fields["item"].text), None)] * len(keys)
        else:
            cell = fields["item"]
            if cell.row != number + 1 or not compact(cell.text):
                raise ValueError(f"항목명이 없는 목록 행입니다 ({name}:{number + 1}).")
            keys = [("material_item", compact(cell.text), plain(cell.text))]
            items = [("", None)]
        for (level, code, part), (item, text) in zip(keys, items):
            rows.append(ListRow(scope, group, name, number + 1, level, code, part, item,
                                tuple(sorted(fields.items())), text))
    return ListTable(scope, group, name, first, tuple(rows))


def list_tables(payload, layout, name):
    tables = payload["tables"]
    if payload.get("tableCount") != len(tables):
        raise ValueError(f"rhwp가 보고한 표 건수와 반환한 표 수가 다릅니다 ({name}).")
    start = 0
    if layout in WINDOWS:
        layout, lead, start, stop, total = WINDOWS[layout]
        if len(tables) != total or any(signature(table) is not None for table in tables[:lead]):
            raise ValueError(f"고시 전문의 표 구성이 검토된 형식과 다릅니다 ({name}).")
        tables = tables[start:stop]
    found = tuple(signature(table) for table in tables)
    for sequence in LAYOUTS[layout]:
        if found == tuple((fields, sub) for _, _, fields, sub in sequence):
            return tuple(table_rows(table, scope, group, f"table-{start + index + 1}")
                         for index, (table, (scope, group, _, _)) in enumerate(zip(tables, sequence)))
    raise ValueError(f"선별급여 목록 별표의 표 구성이 검토된 형식과 다릅니다 ({name}: {found}).")


def annex_lists(path, expected, layout):
    checked_bytes(path, expected)
    try:
        payload = _rhwp_json(path, "export-tables")
    except ExtractionError as error:
        raise ValueError(f"HWP 별표를 읽을 수 없습니다 ({path.name}): {error}") from error
    checked_bytes(path, expected)
    drawn_merges(path, expected, payload)
    return list_tables(payload, layout, path.name)


def amendment_tables(path, expected, specs):
    checked_bytes(path, expected)
    try:
        payload = _rhwp_json(path, "export-tables")
    except ExtractionError as error:
        raise ValueError(f"HWP 개정문을 읽을 수 없습니다 ({path.name}): {error}") from error
    checked_bytes(path, expected)
    drawn_merges(path, expected, payload)
    tables = payload["tables"]
    found = []
    for index, scope, group in specs:
        if index >= len(tables):
            raise ValueError(f"개정문에 검토한 표가 없습니다 ({path.name}: {index + 1}).")
        expected_shape = {fields for options in LAYOUTS.values() for sequence in options
                          for item_scope, item_group, fields, _ in sequence if (item_scope, item_group) == (scope, group)}
        if (signature(tables[index]) or (None,))[0] not in expected_shape:
            raise ValueError(f"개정문 표의 머리행이 검토한 목록과 다릅니다 ({path.name}: {index + 1}).")
        found.append(table_rows(tables[index], scope, group, f"amendment-{index + 1}"))
    return tuple(found)


def notice_date(lines, notice):
    text = "".join(compact(line) for line in lines)
    label = re.escape(notice)
    for pattern in (rf"부칙<제{label}(?:호)?,(\d{{4}})\.(\d{{1,2}})\.(\d{{1,2}})",
                    r"(\d{4})년(\d{1,2})월(\d{1,2})일보건복지부장관",
                    rf"제{label}호\((\d{{4}})\.(\d{{1,2}})\.(\d{{1,2}})"):
        found = re.search(pattern, text)
        if found:
            return f"{found.group(1)}{int(found.group(2)):02d}{int(found.group(3)):02d}"
    return None


def supplement_labels(lines):
    text = "".join(compact(line) for line in lines)
    return tuple((found.group(1), f"{found.group(2)}{int(found.group(3)):02d}{int(found.group(4)):02d}")
                 for found in re.finditer(r"부칙<제(\d{4}-\d+)(?:호)?,(\d{4})\.(\d{1,2})\.(\d{1,2})", text))


def document_lines(path, expected):
    checked_bytes(path, expected)
    try:
        text, _ = _extract_text_payload(path)
    except ExtractionError as error:
        raise ValueError(f"HWP 첨부를 읽을 수 없습니다 ({path.name}): {error}") from error
    checked_bytes(path, expected)
    return tuple(text.splitlines())


SUPPLEMENT_HEAD = re.compile(r"부칙(?:<([^>]*)>|\((?:고시)?([^)]*)\))?(?:제1조\(시행일\))?이고시는")
SUPPLEMENT_END = re.compile(r"\[별표1(?:의2)?\]|\[별지|신·?구조문|현행개정|(?<![「｢])선별급여지정및실시등에관한기준"
                            r"|[「｢]선별급여지정및실시등에관한기준[」｣](?!을)")
SUPPLEMENT_MAIN = re.compile(
    r"(?:제1조\(시행일\))?이고시는(?:(\d{4})년0?(\d{1,2})월0?(\d{1,2})일|(발령한날|고시한날))부터시행한다\.")
PAGE_MARK = re.compile(r"-\d+-|법제처-?/?\d*-?국가법령정보센터")
NOTICE_LABEL = re.compile(r"제(\d{4}-\d+)(?:호)?,")


@dataclass(frozen=True)
class Supplement:
    notice: str | None
    effective: str
    remainder: str
    line: int


def supplement(lines, notice, alias=None):
    names = {notice} | ({alias} if alias else set())
    found = []
    for index, line in enumerate(lines):
        if not re.match(r"\s*부\s*칙", line):
            continue
        rest = PAGE_MARK.sub("", compact("\n".join(lines[index:])))
        head = SUPPLEMENT_HEAD.match(rest)
        if head is None:
            continue
        stated = head[1] or head[2]
        label = NOTICE_LABEL.match(stated)[1] if stated and NOTICE_LABEL.match(stated) else None
        if label is not None and label not in names:
            continue
        end = SUPPLEMENT_END.search(rest, len(head[0]))
        block = rest[:end.start()] if end else rest
        main = SUPPLEMENT_MAIN.search(block)
        if main is None:
            raise ValueError(f"부칙 시행일 문장을 찾을 수 없습니다 ({notice}).")
        effective = f"{main[1]}{int(main[2]):02d}{int(main[3]):02d}" if main[1] else main[4]
        found.append(Supplement(label, effective, block[main.end():], index + 1))
    if not found:
        raise ValueError(f"부칙을 찾을 수 없습니다 ({notice}).")
    labelled = [item for item in found if item.notice in names]
    return (labelled or found)[-1]


def stated_shapes():
    shapes = {}
    for options in LAYOUTS.values():
        for sequence in options:
            for scope, group, fields, sub in sequence:
                if scope != "drug":
                    shapes.setdefault((fields, sub), (scope, group))
    for (fields, sub), shape in list(shapes.items()):
        if "classification" in fields:
            shapes.setdefault((fields, not sub), shape)
    return shapes


COLUMN_FIELDS = frozenset({"copay", "applied_from", "evaluation_cycle", "evaluation_round", "first_designated", "note",
                           "suspended_from", "non_benefit_from"})


def column_rows(table, name):
    names, _ = header(table)
    cells = {(cell["row"], cell["col"]): cell for cell in table["cells"]}
    if table["rows"] != 2 or any(span != 1 for _, _, span in names):
        raise ValueError(f"개정문의 칸 표를 읽을 수 없습니다 ({name}).")
    fields = tuple(sorted((field, Cell(cells[(1, column)]["text"], 2, column + 1)) for field, column, _ in names))
    return ListTable("column", "", name, 1, (ListRow("column", "", name, 2, "column", "", "", "", fields),))


def stated_tables(path, expected):
    checked_bytes(path, expected)
    try:
        payload = _rhwp_json(path, "export-tables")
    except ExtractionError as error:
        raise ValueError(f"HWP 개정문을 읽을 수 없습니다 ({path.name}): {error}") from error
    checked_bytes(path, expected)
    drawn_merges(path, expected, payload)
    shapes = stated_shapes()
    found, unread = [], []
    for index, table in enumerate(payload["tables"]):
        shape = shapes.get(signature(table))
        if shape is None and signature(table) is not None and set(signature(table)[0]) <= COLUMN_FIELDS:
            try:
                found.append(column_rows(table, f"amendment-{index + 1}"))
            except ValueError:
                unread.append(f"amendment-{index + 1}")
            continue
        if shape is None:
            if signature(table) is not None and signature(table)[0] != OLD_DRUG:
                unread.append(f"amendment-{index + 1}")
            continue
        try:
            found.append(table_rows(table, shape[0], shape[1], f"amendment-{index + 1}", elided=True))
        except ValueError:
            unread.append(f"amendment-{index + 1}")
    return tuple(found), tuple(unread)



def hwpx_bytes(path, expected):
    data = checked_bytes(path, expected)
    if data[:2] == b"PK":
        return data
    with tempfile.TemporaryDirectory() as folder:
        target = Path(folder) / "converted.hwpx"
        source = Path(folder) / "source.hwp"
        source.write_bytes(data)
        result = subprocess.run([_rhwp_executable(), "export-hwpx", str(source), str(target)], check=False,
                                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=120)
        if result.returncode != 0 or not target.exists():
            raise ValueError(f"표의 테두리를 읽을 수 없습니다 ({path.name}).")
        return target.read_bytes()


def top_tables(node, inside=False):
    for child in node:
        if child.tag == f"{HWPX_PARAGRAPH}tbl" and not inside:
            yield child
            yield from top_tables(child, True)
        else:
            yield from top_tables(child, inside or child.tag == f"{HWPX_PARAGRAPH}tc")


def own_nodes(node, tag):
    for child in node:
        if child.tag == tag:
            yield child
        elif child.tag != f"{HWPX_PARAGRAPH}tbl":
            yield from own_nodes(child, tag)


def drawn_cells(path, expected):
    archive = zipfile.ZipFile(io.BytesIO(hwpx_bytes(path, expected)))
    head = ElementTree.fromstring(archive.read("Contents/header.xml"))
    borders = {item.get("id"): {side: item.find(f"{HWPX_HEAD}{side}Border").get("type") for side in ("top", "bottom")}
               for item in head.iter(f"{HWPX_HEAD}borderFill")}
    names = sorted((name for name in archive.namelist() if re.fullmatch(r"Contents/section\d+\.xml", name)),
                   key=lambda name: int(re.search(r"\d+", name.rsplit("/", 1)[1]).group()))
    tables = []
    for name in names:
        for table in top_tables(ElementTree.fromstring(archive.read(name))):
            cells = {}
            for cell in own_nodes(table, f"{HWPX_PARAGRAPH}tc"):
                address = cell.find(f"{HWPX_PARAGRAPH}cellAddr")
                text = "".join("".join(item.itertext()) for item in own_nodes(cell, f"{HWPX_PARAGRAPH}t"))
                cells[(int(address.get("rowAddr")), int(address.get("colAddr")))] = (
                    compact(text), borders[cell.get("borderFillIDRef")])
            tables.append(cells)
    return tables


def drawn_merges(path, expected, payload):
    drawn = drawn_cells(path, expected)
    tables = payload["tables"]
    if len(drawn) != len(tables):
        raise ValueError(f"표의 테두리 정보와 표 목록이 맞지 않습니다 ({path.name}).")
    merged = []
    for index, (table, cells) in enumerate(zip(tables, drawn)):
        for cell in table["cells"]:
            found = cells.get((cell["row"], cell["col"]))
            if found is None or found[0] != compact(cell["text"]):
                raise ValueError(f"표의 테두리 정보와 표 내용이 맞지 않습니다 ({path.name}: {index + 1}).")
        starts = {(cell["row"], cell["col"]): cell for cell in table["cells"]}
        for cell in sorted(table["cells"], key=lambda item: (item["row"], item["col"])):
            if compact(cell["text"]) or cells[(cell["row"], cell["col"])][1]["top"] != "NONE" or cell["row"] == 0:
                continue
            above = next((item for item in table["cells"] if item["col"] == cell["col"]
                          and item["row"] + item["rowSpan"] == cell["row"]), None)
            if (above is None or above["colSpan"] != cell["colSpan"]
                    or cells[(above["row"], above["col"])][1]["bottom"] != "NONE"):
                continue
            above["rowSpan"] += cell["rowSpan"]
            table["cells"].remove(starts.pop((cell["row"], cell["col"])))
            merged.append((index, cell["row"] + 1, cell["col"] + 1))
    return tuple(merged)
