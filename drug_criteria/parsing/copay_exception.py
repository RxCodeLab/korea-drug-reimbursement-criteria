from dataclasses import dataclass
import html
import re

from drug_criteria.parsing.conversion_factor import checked_bytes, compact
from drug_criteria.parsing.documents import PARSER_VERSION as DOCUMENT_PARSER_VERSION
from drug_criteria.parsing.documents import ExtractionError, _extract_text_payload, _rhwp_json


PARSER_VERSION = f"copay-exception-1-{DOCUMENT_PARSER_VERSION}"
SPECIAL_CODE = re.compile(r"V\d{3}")
NO_CODE = frozenset({"", "-"})
RANGE = str.maketrans({"～": "~", "∼": "~", "〜": "~", "∽": "~"})
CODE = r"([A-Z]\d{2}(?:\.\d{1,2})?)(?:\s*~\s*([A-Z]?\d{2}(?:\.\d{1,2})?))?"
KCD = re.compile(r"(?<![A-Za-z0-9])(?!V\d{3})" + CODE + r"(?![0-9])")
CELL_CODE = re.compile(r"(?<![A-Za-z0-9/])" + CODE + r"([*†]?)(?![0-9/])")
MORPHOLOGY = re.compile(r"(?<![A-Za-z0-9])M\d{4}/\d(?![0-9])")
LIST_LABEL = re.compile(r"^(?:[가-힣]\.|-|\d+\)|\(\d+\)|[①-⑳])\s*")
PERIOD = re.compile(r"(등록일|적용일|산정특례\s*적용\s*시작일|진단\s*확진일|확진일)\s*(?:로)?\s*부터\s*(\d+)\s*(년|개월|일)")
MAXIMUM = re.compile(r"최대\s*(\d+)\s*일")
UNANCHORED = re.compile(r"환자가\s*(\d+)\s*(년|개월)\s*간\s*해당\s*상병")
PAGE_NUMBER = re.compile(r"-\s*\d+\s*-")
PHARMACY_EXCLUSION_CODE = re.compile(r"특정기호는(V\d{3})으로한다")
HEADER = re.compile(r"\[시행 (\d{4})\. ?(\d{1,2})\. ?(\d{1,2})\.\] \[(보건\S*고시) 제(\d{4}-\d+)호, (\d{4})\. ?(\d{1,2})\. ?"
                    r"(\d{1,2})\., (\S+)\]")
ARTICLE = re.compile(r"(제\d+조(?:의\d+)?)\(([^)]*)\)")
SUPPLEMENT = re.compile(r"<제(\d{4}-\d+)호, ?(\d{4})\. ?(\d{1,2})\. ?(\d{1,2})\.?>")
RATE = re.compile(r"100분의?(\d+)")
BOARD_EFFECTIVE = re.compile(r"이고시는(\d{4})년(\d{1,2})월(\d{1,2})일부터시행")
SECTION_END = ("[별지]", "[별첨", "〔별첨", "신구대조표")
WRAPPED = re.compile(r"(?<=[가-힣])\n(?=[가-힣])")
EXCLUSION_HINT = re.compile(r"제외|아니|아님|않|없|불가|불인정|빠지|빠진|빼")


def spaced(text):
    return " ".join(text.split())


def unwrapped(text):
    return spaced(WRAPPED.sub("", text))



@dataclass(frozen=True)
class AnnexRow:
    table: str
    row: int
    section: str
    group: str
    target: str
    listed_codes: str
    code: str
    target_column: int
    code_column: int
    listed_column: int


@dataclass(frozen=True)
class AnnexReading:
    sha256: str
    tables: int
    rows: tuple[AnnexRow, ...]
    preamble: str = ""
    trailer: str = ""
    outside: str = ""


@dataclass(frozen=True)
class PageText:
    sha256: str
    notice: str
    issued: str
    effective: str
    kind: str
    articles: dict
    supplements: dict


def kcd_codes(text):
    found = []
    for start, end in KCD.findall(text.translate(RANGE)):
        if end:
            end = end if end[0].isalpha() else start[0] + end
            found.append(f"{start}~{end}")
        else:
            found.append(start)
    return ", ".join(dict.fromkeys(found))


def listed_code_cell(text):
    flat = spaced(text.translate(RANGE))
    if not flat:
        return ""
    morphology = MORPHOLOGY.findall(flat)
    rest = MORPHOLOGY.sub(" ", flat)
    codes = []
    for start, end, marker in CELL_CODE.findall(rest):
        if end:
            end = end if end[0].isalpha() else start[0] + end
            codes.append(f"{start}~{end}{marker}")
        else:
            codes.append(f"{start}{marker}")
    leftover = re.sub(r"[\s,，、()]", "", CELL_CODE.sub("", rest))
    if not codes or leftover:
        raise ValueError(f"상병코드 칸을 해석할 수 없습니다 ({flat}).")
    listed = ", ".join(codes)
    return f"{listed} ({', '.join(morphology)})" if morphology else listed


def label_free(text):
    return LIST_LABEL.sub("", spaced(text))


def registration_periods(text):
    flat = spaced(text)
    found = [compact(origin) + f"부터 {amount}{unit}" for origin, amount, unit in PERIOD.findall(flat)]
    found += [f"최대 {days}일" for days in MAXIMUM.findall(flat)]
    if not found:
        found = [f"{amount}{unit} (기산일 명시 없음)" for amount, unit in UNANCHORED.findall(flat)]
    return "; ".join(dict.fromkeys(found))


def _grid(table):
    grid = {}
    for cell in table["cells"]:
        if cell.get("nested"):
            raise ValueError("특정기호 표에 중첩 표가 있습니다.")
        for row in range(cell["row"], cell["row"] + cell["rowSpan"]):
            for column in range(cell["col"], cell["col"] + cell["colSpan"]):
                if (row, column) in grid:
                    raise ValueError("특정기호 표의 셀이 겹칩니다.")
                grid[(row, column)] = cell
    if len(grid) != table["rows"] * table["cols"]:
        raise ValueError("특정기호 표에 빈 격자가 있습니다.")
    return grid


def header_of(table, grid):
    return tuple(compact(grid[(0, column)]["text"]) for column in range(table["cols"]))


def is_code_table(table):
    if not table["rows"] or not table["cols"]:
        return False
    grid = _grid(table)
    return header_of(table, grid)[-1] == "특정기호"


def table_rows(table, name):
    grid = _grid(table)
    header = header_of(table, grid)
    columns = table["cols"]
    listed = header[2] == "상병코드" if columns == 4 else False
    if columns not in (2, 3, 4) or (columns == 4 and not listed and header[1:3] != ("대상", "대상")):
        raise ValueError(f"특정기호 표의 머리행을 알 수 없습니다 ({name}: {header}).")
    rows = []
    section_cell, section_header, subgroup = None, "", ""
    for number in range(1, table["rows"]):
        cells = [grid[(number, column)] for column in range(columns)]
        code_cell = cells[-1]
        content = cells[1:-1] if columns > 2 else cells[:-1]
        if not any(cell["row"] == number for cell in content):
            continue
        section = cells[0] if columns > 2 else None
        if section is not section_cell and (section is None or spaced(section["text"])):
            section_cell, section_header, subgroup = section, "", ""
        raw = spaced(code_cell["text"])
        codes = list(dict.fromkeys(SPECIAL_CODE.findall(raw)))
        if len(codes) > 1 or (not codes and raw not in NO_CODE) or (codes and SPECIAL_CODE.sub("", compact(raw))):
            raise ValueError(f"특정기호 칸을 해석할 수 없습니다 ({name}:{number + 1}: {raw}).")
        if listed:
            target_cell, listed_cell = cells[1], cells[2]
            target, codes_listed = spaced(target_cell["text"]), listed_code_cell(listed_cell["text"])
            target_column, listed_column = 2, 3
        else:
            parts = []
            for cell in content:
                if not parts or parts[-1] is not cell:
                    parts.append(cell)
            target = " / ".join(spaced(cell["text"]) for cell in parts if spaced(cell["text"]))
            codes_listed = kcd_codes(target)
            target_column = listed_column = content.index(parts[-1]) + 1 + (1 if columns > 2 else 0)
        if not codes:
            if codes_listed and listed:
                raise ValueError(f"상병코드는 있으나 특정기호가 없습니다 ({name}:{number + 1}).")
            if not section_header:
                section_header = target
            else:
                subgroup = target
            continue
        if subgroup and not target.startswith("-"):
            subgroup = ""
        group = " > ".join(part for part in (section_header, subgroup) if part)
        section_text = spaced(section_cell["text"]) if section_cell is not None else ""
        rows.append(AnnexRow(name, number + 1, section_text, group, target, codes_listed, codes[0], target_column,
                             columns, listed_column))
    return tuple(rows)


def annex_reading(path, expected):
    checked_bytes(path, expected)
    try:
        payload = _rhwp_json(path, "export-tables")
    except ExtractionError as error:
        raise ValueError(f"별표 파일을 읽을 수 없습니다 ({path.name}): {error}") from error
    tables = payload["tables"]
    if payload.get("tableCount") != len(tables):
        raise ValueError(f"rhwp가 보고한 표 건수와 반환한 표 수가 다릅니다 ({path.name}).")
    checked_bytes(path, expected)
    found = [(index, table) for index, table in enumerate(tables) if is_code_table(table)]
    if len(found) > 1:
        raise ValueError(f"특정기호 표가 둘 이상입니다 ({path.name}).")
    if not found:
        return AnnexReading(expected, 0, ())
    index, table = found[0]
    rows = table_rows(table, f"table-{index + 1}")
    try:
        text, _ = _extract_text_payload(path)
    except ExtractionError as error:
        raise ValueError(f"별표 파일을 읽을 수 없습니다 ({path.name}): {error}") from error
    checked_bytes(path, expected)
    cells = "".join(compact(cell["text"]) for item in tables for cell in item["cells"])
    header = header_of(table, _grid(table))[0]
    preamble = preamble_of(text, header)
    trailer = trailer_of(text, cells)
    outside = outside_text(text, header, table_text(table), cells)
    check_listed_codes(path, text, rows, f"{preamble} {trailer}")
    return AnnexReading(expected, len(found), rows, preamble, trailer, outside)


def board_reading(path, expected, notice, issued, kind, annexes, nested):
    checked_bytes(path, expected)
    try:
        payload = _rhwp_json(path, "export-tables")
        text, _ = _extract_text_payload(path)
    except ExtractionError as error:
        raise ValueError(f"고시 첨부를 읽을 수 없습니다 ({path.name}): {error}") from error
    checked_bytes(path, expected)
    tables = payload["tables"]
    if payload.get("tableCount") != len(tables):
        raise ValueError(f"rhwp가 보고한 표 건수와 반환한 표 수가 다릅니다 ({path.name}).")
    layered = [index for index, table in enumerate(tables) if any(cell.get("nested") for cell in table["cells"])]
    found = [(index, table) for index, table in enumerate(tables) if index not in layered and is_code_table(table)]
    if len(found) != annexes or len(layered) != nested or any(index < found[-1][0] for index in layered):
        raise ValueError(f"고시 첨부의 특정기호 표 구성이 검토본과 다릅니다 ({path.name}).")
    flat = compact(text)
    year, month, day = issued[:4], int(issued[4:6]), int(issued[6:])
    if f"보건복지부고시제{notice}호" not in flat or f"{year}년{month}월{day}일" not in flat:
        raise ValueError(f"고시 첨부의 고시 번호나 발령일이 검토본과 다릅니다 ({path.name}).")
    lines = text.split("\n")
    marks = [index for index, line in enumerate(lines) if compact(line) == "부칙"]
    heads = [next((index for index, line in enumerate(lines) if compact(line).startswith(f"[별표{number}]")), None)
             for number in range(1, annexes + 1)]
    if len(marks) != 1 or None in heads or heads != sorted(heads) or marks[0] > heads[0]:
        raise ValueError(f"고시 첨부에서 부칙과 별표의 위치를 확인할 수 없습니다 ({path.name}).")
    supplement = spaced(" ".join(lines[marks[0] + 1:heads[0]]))
    stated = BOARD_EFFECTIVE.findall(compact(supplement))
    if len(stated) != 1:
        raise ValueError(f"고시 첨부의 부칙에서 시행일을 하나로 특정할 수 없습니다 ({path.name}).")
    effective = "".join((stated[0][0], f"{int(stated[0][1]):02d}", f"{int(stated[0][2]):02d}"))
    every = "".join(compact(cell["text"]) for table in tables for cell in table["cells"])
    readings = []
    for (index, table), start, following in zip(found, heads, heads[1:] + [len(lines)], strict=True):
        end = next((position for position in range(start + 1, following)
                    if compact(lines[position]).startswith(SECTION_END) and compact(lines[position]) not in every),
                   following)
        section = "\n".join(lines[start:end])
        rows = table_rows(table, f"table-{index + 1}")
        cells = "".join(compact(cell["text"]) for cell in table["cells"])
        header = header_of(table, _grid(table))[0]
        preamble = preamble_of(section, header)
        trailer = trailer_of(section, cells)
        outside = outside_text(section, header, cells, cells)
        check_listed_codes(path, section, rows, f"{preamble} {trailer}")
        readings.append(AnnexReading(expected, 1, rows, preamble, trailer, outside))
    page = PageText(expected, notice, issued, effective, kind, {}, {notice: (supplement,)})
    return page, tuple(readings)


def check_listed_codes(path, text, rows, notes):
    stated = set(SPECIAL_CODE.findall(compact(text)))
    parsed = {row.code for row in rows}
    if stated != parsed | set(SPECIAL_CODE.findall(compact(notes))):
        raise ValueError(f"별표 본문의 특정기호와 표에서 읽은 특정기호가 다릅니다 ({path.name}: "
                         f"{sorted(stated ^ parsed)}).")


def preamble_of(text, first_header):
    raw = text.split("\n")
    kept = [index for index, line in enumerate(raw) if spaced(line)]
    lines = [spaced(raw[index]) for index in kept]
    stop = next((index for index, line in enumerate(lines)
                 if compact("".join(lines[index:index + len(first_header)])).startswith(first_header)
                 and first_header.startswith(compact(line))), None)
    if stop is None:
        return ""
    return unwrapped("\n".join(raw[:kept[stop]]))


def table_text(table):
    return "".join(compact(cell["text"]) for cell in table["cells"])


def outside_text(text, first_header, code_cells, cells):
    lines = [spaced(line) for line in text.split("\n") if spaced(line) and not PAGE_NUMBER.fullmatch(spaced(line))]
    stop = next((index for index, line in enumerate(lines)
                 if compact("".join(lines[index:index + len(first_header)])).startswith(first_header)
                 and first_header.startswith(compact(line))), 0)
    end = len(lines)
    while end and compact(lines[end - 1]) not in cells:
        end -= 1
    found = [(index, line) for index, line in enumerate(lines) if compact(line) not in code_cells]
    middle = [line for index, line in found if stop <= index < end]
    if middle and not compact(middle[0]).startswith(SECTION_END):
        raise ValueError(f"특정기호 표 안이나 뒤에 머리말로 읽지 않은 문장이 있습니다 ({middle[0][:40]}).")
    kept, run = [], 0
    for line in lines:
        if compact(line) in code_cells:
            run += 1
            continue
        if run:
            kept.append(f"<표 {run}줄>")
        kept.append(line)
        run = 0
    return "\n".join(kept + ([f"<표 {run}줄>"] if run else []))


def trailer_of(text, cells):
    raw = text.split("\n")
    kept = [index for index, line in enumerate(raw)
            if spaced(line) and not PAGE_NUMBER.fullmatch(spaced(line))]
    end = len(kept)
    while end and compact(raw[kept[end - 1]]) not in cells:
        end -= 1
    if end == len(kept):
        return ""
    return unwrapped("\n".join(line for line in raw[kept[end]:] if not PAGE_NUMBER.fullmatch(spaced(line))))


def pharmacy_terms(preamble):
    flat = compact(preamble.translate(RANGE))
    old = re.fullmatch(r".*?산정특례대상-(상급종합병원.*?본인일부부담)-다만,(.*?산정특례대상에서제외)", flat)
    new = re.fullmatch(r".*?산정특례대상(?:\(제6조관련\))?1\.(상급종합병원.*?다음표와같다\.)2\.(제1호에도불구하고.*)",
                       flat)
    found = old or new
    if found is None:
        raise ValueError(f"약국 별표 머리말을 해석할 수 없습니다 ({spaced(preamble)}).")
    marker = re.search(r"다만\s*,|2\.\s*제\s*1\s*호에도", preamble)
    clause = spaced(preamble[marker.end():] if old else preamble[marker.start() + 2:].lstrip(" ."))
    terms = {"pharmacy_rates_stated": ", ".join(re.findall(r"100분의(\d+)", found[1])),
             "exclusions": clause}
    code = PHARMACY_EXCLUSION_CODE.findall(found[2])
    if len(code) > 1 or (new and not code) or (old and code):
        raise ValueError(f"약국 별표 머리말의 제외 특정기호를 해석할 수 없습니다 ({spaced(preamble)}).")
    if code:
        terms["exclusion_code"] = code[0]
    return terms


def registration_terms(preamble):
    flat = compact(preamble.translate(RANGE))
    body = (flat.split("대상", 1)[1] if "대상" in flat else "") if flat.startswith("[별표") else flat
    if not body:
        return {}
    periods = re.findall(r"등록일로부터(\d+)(년|개월)간", body)
    if not periods:
        raise ValueError(f"별표 머리말에서 등록 기간을 찾을 수 없습니다 ({spaced(preamble)}).")
    terms = {"registration_period": f"등록일부터 {periods[0][0]}{periods[0][1]}"}
    exceptions = [f"{subject}: 등록일부터 {amount}{unit}" for subject, amount, unit in
                  re.findall(r"(?:단,|며,)([^,.]+?)은등록일로부터(\d+)(년|개월)간", body)]
    if exceptions:
        terms["registration_exceptions"] = "; ".join(exceptions)
    excluded = [f"{name}({codes})" for name, codes in
                re.findall(r"([가-힣]+)\(?([A-Z]\d{2}~[A-Z]\d{2})\)\)?은등록에서제외", body)]
    if excluded:
        terms["registration_excluded"] = "; ".join(excluded)
    hints = len(EXCLUSION_HINT.findall(body))
    if len(periods) != 1 + len(exceptions) or body.count("등록에서제외") != len(excluded) or hints != len(excluded):
        raise ValueError(f"별표 머리말의 등록 요건을 모두 해석하지 못했습니다 ({spaced(preamble)}).")
    return terms


def _blocks(document):
    body = re.sub(r"<script.*?</script>", " ", document, flags=re.S)
    return re.split(r'<a name="', body)


def _plain(fragment):
    return spaced(html.unescape(re.sub(r"<[^>]+>", " ", fragment)))


def page_text(document, expected):
    blocks = _blocks(document)
    head = _plain(blocks[0])
    found = HEADER.findall(head)
    if len(found) != 1:
        raise ValueError("법령 본문 머리에서 시행일과 고시 번호를 하나로 특정할 수 없습니다.")
    year, month, day, _, notice, issue_year, issue_month, issue_day, kind = found[0]
    articles, supplements = {}, {}
    for block in blocks[1:]:
        anchor, _, rest = block.partition('"')
        text = _plain(rest.partition(">")[2])
        if re.fullmatch(r"J\d+-\d+:\d+", anchor):
            match = ARTICLE.search(text)
            if match is None:
                if re.match(r"제\d+조(?:의\d+)?\s*삭제", text):
                    continue
                raise ValueError(f"조문 제목을 찾을 수 없습니다 ({anchor}).")
            if match[1] in articles:
                raise ValueError(f"같은 조문 번호가 둘 이상입니다 ({match[1]}).")
            articles[match[1]] = (match[2], text[match.start():])
        elif anchor == "ar":
            match = SUPPLEMENT.search(text)
            if match is None:
                continue
            body = text[match.end():]
            supplements.setdefault(match[1], []).append(body)
    return PageText(expected, notice, f"{issue_year}{int(issue_month):02d}{int(issue_day):02d}",
                    f"{year}{int(month):02d}{int(day):02d}", kind, articles,
                    {notice: tuple(texts) for notice, texts in supplements.items()})


def page_reading(path, expected):
    data = checked_bytes(path, expected)
    return page_text(data.decode("utf-8"), expected)


def rates(text):
    return tuple(dict.fromkeys(RATE.findall(compact(text))))


def provisos(text):
    flat = compact(text)
    found = re.findall(r"다만[^.]*?시행한다\.", flat)
    if re.search(r"다음각호의구분에의한날부터시행", flat):
        found.append(re.search(r"이고시는다음각호의구분에의한날부터시행한다\..*", flat)[0])
    return tuple(found)


def notice_text(path, expected):
    checked_bytes(path, expected)
    try:
        text, _ = _extract_text_payload(path)
    except ExtractionError as error:
        raise ValueError(f"고시 첨부를 읽을 수 없습니다 ({path.name}): {error}") from error
    checked_bytes(path, expected)
    return text
