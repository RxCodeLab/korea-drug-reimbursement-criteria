import re
from collections import defaultdict
from dataclasses import dataclass, field

from drug_criteria.parsing.documents import extract_document
from drug_criteria.parsing.hira_dates import DATE, first_date
from drug_criteria.parsing.hira_onc import comparison_identity, compact, disease_heading, grid_text, hwp_grid, section_name


PARSER_VERSION = "hira-onc-notices-3"
ANNOTATION = re.compile(r"\(\s*(?:개정\s*)?제\s*\d{4}\s*-\s*\d+\s*호\s*:?[^)]*\)")
MARK = re.compile(r"<\s*(?:신\s*설|변\s*경|추\s*가|삭\s*제|문구\s*삭제|문구\s*추가|문구\s*변경)\s*>")
PARTIAL = re.compile(r"생\s*략|현행과\s*같음|[⋯…⁝]|\(\s*중\s*략\s*\)")
DELETION = re.compile(r"<\s*삭\s*제\s*>|\(\s*삭\s*제\s*\)")
ADDITION = re.compile(r"<\s*신\s*설\s*>")
REGIMEN_HEADERS = frozenset({"항암요법", "항암제병용요법", "항암화학요법", "항앙요법"})
LEVEL = re.compile(r"^\s*(?:\d+|[가-하])\.\s*\S")
FAMILY_ALIASES = {"간담도암": frozenset({"간암", "담도암"})}
OLD_COLUMNS = frozenset({"개정전", "변경전", "현행공고세부인정사항", "현행"})
NEW_COLUMNS = frozenset({"개정후", "변경후", "개정공고의견조회(안)"})
BODY_COLUMNS = frozenset({"세부인정기준및방법", "세부인정사항", "기준및방법", "공고의견조회(안)"})
BLOCK_SIDES = {"신설": "new", "변경": "new", "삭제": "deleted", "해설": "commentary", "대비": "commentary", None: "body"}


def addenda_dates(text):
    addenda = re.search(r"부\s*칙", text)
    if not addenda:
        return []
    section = text[addenda.end():]
    stop = re.search(r"개정\s*내역|변경\s*대비표|개정\s*공고\s*해설|\[표\]", section)
    section = section[:stop.start()] if stop else section[:800]
    return sorted({value for match in re.finditer(rf"({DATE})\s*\.?\s*(?:부터\s*)?시행", section)
                   if (value := first_date(match[1]))})


def clean_value(text):
    return compact(MARK.sub("", ANNOTATION.sub("", text)))


def header_label(header):
    label = compact(header)
    return "항암요법" if label in {"항암화학요법", "항앙요법"} else label


def row_cells(headers, rows):
    parts = []
    first = None
    for fields in rows:
        values = []
        for index, (header, value) in enumerate(zip(headers, fields, strict=True)):
            if header_label(header) in {"연번", "구연번"}:
                continue
            shown = value if first is None or value != first[index] else ""
            if clean_value(shown):
                values.append((header_label(header), clean_value(shown)))
        parts.append(tuple(values))
        first = first or fields
    return tuple(parts)


def cells_signature(cells):
    return "|".join("".join(f"{label}:{value}" for label, value in row) for row in cells)


def row_signature(headers, rows):
    return cells_signature(row_cells(headers, rows))


def strip_outside_digits(pattern):
    return lambda value: re.sub(rf"(?<!\d){pattern}|{pattern}(?!\d)", "", value)


TEXT_RULES = {
    "footnote_mark": lambda value: re.sub(r"주\d{1,2}(?![\d회차일주개시])", "", value),
    "reference_mark": lambda value: re.sub(r"※(?!삭제)", "", value),
    "quotes": lambda value: re.sub(r"[‘’“”'\"`]", "", value),
    "punctuation": strip_outside_digits(r"[.,]"),
}
STRUCTURE_RULES = ("row_break", "field_label")
FORMATTING_RULES = frozenset({*STRUCTURE_RULES, *TEXT_RULES})


def formatting_key(cells, rules=FORMATTING_RULES):
    rows = [list(row) for row in cells]
    if "row_break" in rules:
        merged = {}
        for row in rows:
            for label, value in row:
                merged[label] = merged.get(label, "") + value
        rows = [list(merged.items())] if merged else []
    keyed = []
    for row in rows:
        values = []
        for label, value in row:
            for name, rule in TEXT_RULES.items():
                if name in rules:
                    value = rule(value)
            if value:
                values.append(value if "field_label" in rules else f"{label}:{value}")
        keyed.append(tuple(values))
    return tuple(keyed)


@dataclass
class NoticeRow:
    families: tuple[str, ...]
    alias: bool
    side: str
    regimen: str
    sections: tuple[str, ...]
    stage: str | None
    signature: str
    cells: tuple
    partial: bool
    deleted: bool
    added: bool
    annotations: tuple[str, ...]
    table: str
    row: int
    attachment: int
    block: str | None


@dataclass
class NoticeReading:
    rows: list[NoticeRow]
    segments: dict[str, str]
    text: str
    addenda: list[str]
    unread: int
    tabular: bool


HEADER_CORRECTIONS = {(("기타암",), ("연번", "항암요법", "투여대상")): ("연번", "대상질환", "항암요법")}


def cell_ordinal(child):
    cells = [step["cell"] for step in child.get("containerPath") or () if "cell" in step]
    if not cells:
        raise ValueError("항암 공고의 중첩 표 위치를 확인할 수 없습니다")
    return cells[-1]


@dataclass
class _Reader:
    families: frozenset
    rows: list = field(default_factory=list)
    segments: dict = field(default_factory=lambda: defaultdict(str))
    family: frozenset | None = None
    alias: bool = False
    level1: str | None = None
    level2: str | None = None
    bracket: str | None = None
    block: str | None = None
    unread: int = 0
    attachment: int = 0

    def family_of(self, name):
        key = disease_heading(name)
        if not key:
            return None, False
        if key in self.families:
            return frozenset([key]), False
        if key in FAMILY_ALIASES:
            return (FAMILY_ALIASES[key] & self.families) or None, True
        hits = frozenset(family for family in self.families
                         if key == family.split("/")[0] or key.replace("다발성", "다발") == family)
        return hits or None, True

    def state(self):
        return self.family, self.alias, self.level1, self.level2, self.bracket

    def restore(self, state):
        self.family, self.alias, self.level1, self.level2, self.bracket = state

    def line(self, line, following=""):
        line = line.strip()
        if not line:
            return
        key = compact(line)
        for family in self.family or ():
            self.segments[family] += key
        if key in {"신설", "변경", "삭제"} or key.startswith("변경(전부개정)"):
            self.block = key[:2]
            return
        if key in {"개정공고해설", "공고해설"}:
            self.block = "해설"
            return
        if key in {"변경대비표", "신구대비표"}:
            self.block = "대비"
            return
        cells = [cell.strip() for cell in line.split(" | ")]
        numbered = len(cells) == 3 and cells[0].isdigit() and not cells[1]
        if numbered or re.match(r"^\s*\d+(?:-\d+)?\.?\s*\S", cells[0]):
            name = f"{cells[0]}. {cells[2]}" if numbered else cells[0]
            found, alias = self.family_of(name.split("[")[0])
            if (not found and following and "|" not in following and not following.strip().startswith("[")
                    and not LEVEL.match(following)):
                found, alias = self.family_of(name + following.split("[")[0])
            if found:
                self.family, self.alias = found, alias
                self.level1 = self.level2 = self.bracket = None
                return
        if line.startswith("[") and "명시" in line:
            self.bracket, self.level1, self.level2 = section_name(line), None, None
            return
        if self.family and len(cells) == 1:
            if re.match(r"^\d+\.\s*\S", line) and ("요법" in key or "투여단계" in key):
                self.level1, self.level2 = section_name(line), None
            elif re.match(r"^[가-하]\.\s*\S", line) and ("투여단계" in key or "요법" in key):
                self.level2 = section_name(line)

    def headings(self, text):
        for line in text.split("\n"):
            for part in re.split(r"(?=(?<!\S)[가-하]\.\s)", line):
                self.line(part)

    def table(self, table, side, path):
        grid = hwp_grid(table)
        header = [compact(grid_text(cell)) for cell in grid[0]]
        if header and header[0] == "연번" and REGIMEN_HEADERS & set(header):
            self.regimen_table(table, grid, header, side, path)
            return
        roles = []
        for name in header:
            if name in OLD_COLUMNS:
                roles.append("old")
            elif name in NEW_COLUMNS:
                roles.append("new")
            elif name in BODY_COLUMNS:
                roles.append(side)
            elif name == "구분":
                roles.append("context")
            elif any(word in name for word in ("사유", "근거", "경과")):
                roles.append("skip")
            else:
                roles.append(None)
        if {"context", "old", "new"} & set(roles):
            for row in range(1, table["rows"]):
                seen = set()
                for col, role in enumerate(roles):
                    cell = grid[row][col]
                    if cell is None or id(cell) in seen or role == "skip":
                        continue
                    seen.add(id(cell))
                    if role in {"old", "new"}:
                        state = self.state()
                        self.cell(cell, role, path)
                        if role == "old":
                            self.restore(state)
                    else:
                        self.cell(cell, side if role == "context" else role or side, path)
            return
        seen = set()
        for row in range(table["rows"]):
            cells = grid[row]
            if not any(cell and cell.get("nested") for cell in cells):
                self.line(" | ".join(grid_text(cell) for cell in cells))
                continue
            for cell in cells:
                if cell is None or id(cell) in seen:
                    continue
                seen.add(id(cell))
                self.cell(cell, side, path)

    def cell(self, cell, side, path):
        nested = sorted(cell.get("nested", []), key=lambda item: item["containerPath"][-1]["paragraph"])
        lines = cell["text"].split("\n")
        done = 0
        for child in nested:
            paragraph = child["containerPath"][-1]["paragraph"]
            for index in range(done, min(paragraph + 1, len(lines))):
                self.headings(lines[index])
            done = max(done, min(paragraph + 1, len(lines)))
            self.table(child, side, f"{path}/{cell_ordinal(child)}/{child['index']}")
        for index in range(done, len(lines)):
            self.headings(lines[index])

    def regimen_table(self, table, grid, header, side, path):
        if not self.family:
            self.unread += table["rows"] - 1
            return
        header = list(HEADER_CORRECTIONS.get((tuple(sorted(self.family)), tuple(header)), header))
        column = next(index for index, name in enumerate(header) if name in REGIMEN_HEADERS)
        groups = []
        for row in range(1, table["rows"]):
            cells = grid[row]
            fields = [grid_text(cell) for cell in cells]
            anchor = id(cells[0]) if cells[0] else None
            if groups and anchor and groups[-1][0] == anchor:
                groups[-1][2].append(fields)
            else:
                groups.append((anchor, row, [fields]))
        for _, number, rows in groups:
            regimen = rows[0][column]
            if not compact(MARK.sub("", regimen)) or regimen.strip() == "-":
                continue
            stage = None
            if "투여단계" in header:
                stage = compact(rows[0][header.index("투여단계")])
            elif self.level2 and "투여단계" in self.level2:
                stage = self.level2.split(":", 1)[-1]
            joined = " ".join(" ".join(fields) for fields in rows)
            self.rows.append(NoticeRow(
                families=tuple(sorted(self.family)), alias=self.alias, side=side,
                regimen=comparison_identity(MARK.sub("", ANNOTATION.sub("", regimen))),
                sections=tuple(section for section in (self.bracket, self.level1, self.level2) if section),
                stage=stage, signature=row_signature(header, rows), cells=row_cells(header, rows),
                partial=bool(PARTIAL.search(joined)),
                deleted=bool(DELETION.search(joined)), added=bool(ADDITION.search(joined)),
                annotations=tuple(ANNOTATION.findall(joined)), table=path, row=number,
                attachment=self.attachment, block=self.block,
            ))


def read_notice(files, families, *, enactment=False):
    reader = _Reader(frozenset(families))
    texts, tabular = [], True
    for path, fmt, ordinal in files:
        text = extract_document(path, fmt)
        texts.append(text)
        reader.attachment = ordinal
        if fmt not in {"hwp", "hwpx"}:
            tabular = False
            continue
        lines = text.split("\n")
        position = 0
        for positioned in sorted(text.tables, key=lambda item: item.start):
            for index in range(position, max(position, positioned.start)):
                reader.line(lines[index], lines[index + 1] if index + 1 < len(lines) else "")
            table = positioned.table
            path_id = f"table-{table['index']}"
            if table["rows"] * table["cols"] == 1 and not any(cell.get("nested") for cell in table["cells"]):
                for line in table["cells"][0]["text"].split("\n"):
                    reader.line(line)
            else:
                reader.table(table, BLOCK_SIDES[reader.block], path_id)
            position = max(position, positioned.end)
        for index in range(position, len(lines)):
            reader.line(lines[index])
    rows = reader.rows
    for row in rows:
        if row.side == "body" and not enactment:
            row.side = "commentary"
    if not any(row.side in {"new", "old", "body"} for row in rows):
        for row in rows:
            if row.side == "commentary":
                row.side = "new"
    joined = "\n".join(texts)
    return NoticeReading(rows, dict(reader.segments), compact(joined), addenda_dates(joined), reader.unread, tabular)
