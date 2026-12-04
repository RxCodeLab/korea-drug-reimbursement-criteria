import re
from collections import defaultdict

from drug_criteria.contracts.text_normalization import normalize_punctuation
from drug_criteria.contracts.hira_records import sha256
from drug_criteria.parsing.documents import _rhwp_json
from drug_criteria.parsing.hira_dates import first_date, notice_no


CHAPTER = ["Ⅰ. 항암요법", "주요 암종별 항암요법"]


NUMBER = re.compile(r"\d+(?:[-–]\d+)?")


FOOTNOTE_REF = re.compile(r"주\s*(\d+)(?!\d|\s*(?:회|일|차|주기|개월))|([*＊])")


FOOTNOTE_START = re.compile(r"^\s*(?:주\s*(\d+)\s*[.．:：]|[*＊])\s*")


PARTIAL = re.compile(r"생\s*략|현행과\s*같음|[⋯…]|<(?:삭\s*제|추\s*가|변\s*경|신\s*설)>")


CHANGE_MARK = re.compile(r"\s*<변\s*경>")


DELETE_MARK = re.compile(r"\s*<삭\s*제>\s*$")


SERIAL_MARK = re.compile(r"\s*<(신\s*설|변\s*경|삭\s*제)>\s*$")


INSTITUTION_SCOPE = "면역관문억제제급여인정기관관련‘주’사항"


INSTITUTION_CLAUSE = re.compile(r"(?ms)^[^\S\n]*▪[^\S\n]*급여인정[ \t]*기관.*?(?=^[^\S\n]*▪[^\S\n]*급여인정[ \t]*기간)")


NOTE_DELETE = re.compile(r"주\s*(\d+)\s*<삭\s*제>")


OMISSION = re.compile(r"\(\s*중\s*략\s*\)")


FORMAT_ORDER = {"hwpx": 0, "hwp": 1}


REGIMEN_HEADERS = {"항암요법", "항암제병용요법"}


def compact(text):
    return re.sub(r"\s+", "", normalize_punctuation(text)).casefold()


def clean(text):
    return normalize_punctuation(text).strip()


def heading_context(text):
    key = compact(text).strip("[]")
    if "투여대상" in key and "명시" in key:
        return "대상·단계 명시" if "명시된" in key else "대상·단계 미명시"
    return key


def section_name(text):
    key = heading_context(re.sub(r"^\s*(?:\d+|[가-하])\.\s*", "", text))
    return re.sub(r"\([a-z][a-z-]*\)$", "", key)


def row_key(tumor, path, serial):
    scope = [heading_context(heading) for heading in path[len(CHAPTER) + 1:]]
    return f"Ⅰ/{tumor}/" + "/".join([*scope, serial])


def header_columns(headers):
    normalized = [compact(text or "") for text in headers]
    if normalized and normalized[0] == "연번":
        return next((col for col, value in enumerate(normalized) if value in REGIMEN_HEADERS), None)
    return None


def row_text(headers, fields):
    return "\n".join(f"{header}: {value}" for header, value in zip(headers, fields, strict=True) if value)


def regimen_name(text):
    name = re.split(r"\n\s*\((?:개정\s*)?제\s*\d{4}", text, maxsplit=1)[0]
    name = re.split(r"\n\s*[※○]", name, maxsplit=1)[0]
    return " ".join(name.split())


def regimen_identity(text):
    name = re.split(r"\n\s*[∙▪\uf09f]\s*투여대상", text, maxsplit=1)[0]
    return compact(FOOTNOTE_REF.sub("", regimen_name(name))).strip(", ")


def disease_heading(text):
    name = re.sub(r"^\d+(?:[-–]\d+)?\.", "", compact(text)).split("(", 1)[0]
    return name


def table_disease(row):
    headers = list(map(compact, row["headers"]))
    return next((compact(regimen_name(DELETE_MARK.sub("", row["fields"][headers.index(header)])))
                 for header in ("주요암종", "대상질환")
                 if header in headers), None)


def labels(text):
    return {match[1] or "*" for match in FOOTNOTE_REF.finditer(text)}


def row_labels(fields):
    refs = set()
    for field in fields:
        inline = re.search(r"(?m)^\s*[*＊]\s+\S", field)
        refs.update(labels(field) - ({"*"} if inline else set()))
    return refs


def footnote(label, text, locator):
    return {"label": label, "text": text, "locator": locator}


def hwp_grid(table):
    rows = [[None] * table["cols"] for _ in range(table["rows"])]
    for cell in table["cells"]:
        for row in range(cell["row"], cell["row"] + cell.get("rowSpan", 1)):
            for col in range(cell["col"], cell["col"] + cell.get("colSpan", 1)):
                if rows[row][col] is not None:
                    raise ValueError("rhwp 병합 셀 좌표가 겹칩니다")
                rows[row][col] = cell
    return rows


def grid_text(cell):
    return clean(cell["text"]) if cell else ""


def structured_changes(tables, artifact):
    action = None
    failures, drafts = [], []
    for table in tables:
        grid = hwp_grid(table)
        first = compact(grid_text(grid[0][0]))
        if table["cols"] == 1 and first in {"신설", "변경", "삭제"}:
            action = first
            continue
        if first in {"변경대비표", "개정공고해설"}:
            action = None
        detail_header = compact(grid_text(grid[0][-1]))
        if not action or first != "구분" or not (
            "세부인정기준" in detail_header or action == "삭제" and detail_header == "세부인정사항"
        ):
            failures.append({"kind": "source_range", "locator": {"artifact": artifact,
                             "section": table["section"], "table": table["index"]},
                             "reason": "개정 적용 표 외 원문"})
            continue
        for child_row, outer_row in enumerate(grid[1:], 1):
            tumor_cell, content = outer_row[0], outer_row[-1]
            heading = grid_text(tumor_cell)
            family = disease_heading(heading)
            locator = {"artifact": artifact, "section": table["section"], "table": table["index"],
                       "paragraph": table["paragraph"], "outer_row": child_row}
            children = content.get("nested", []) if content else []
            proposals = []
            if action == "변경" and compact(grid_text(tumor_cell)).startswith(INSTITUTION_SCOPE):
                listed = compact(heading).partition("(")[2].removesuffix(")")
                names = re.split(r"(?:^|,)\d+(?:-\d+)?\.", listed)[1:]
                diseases = {name for name in names if name}
                clause = INSTITUTION_CLAUSE.search(grid_text(content))
                if diseases and clause and "<변경>" in clause[0]:
                    drafts.append({"diseases": sorted(diseases),
                                   "institution_clause": clause[0].replace(
                        "<변경>", ":").replace("기관 :", "기관:").strip(), "locator": locator, "action": action})
                    continue
            if family:
                context = grid_text(content)
                scope = [clean(line) for line in context.splitlines()
                         if line.strip().startswith("[") and "명시" in line]
                scope.extend(clean(line) for line in context.splitlines()
                             if re.match(r"^\s*(?:\d+|[가-하])\.\s*\S", line)
                             and ("요법(" in compact(line) or compact(line).endswith("요법")
                                  or "투여단계:" in compact(line)))
                myeloma_sections = [line for line in context.splitlines() if re.fullmatch(
                    r"(?:\d+\.\s*)?(?:새로이 진단된 다발골수종|이전 치료에 실패한 경우)", line.strip()
                )]
                regimen_tables = [child for child in children if header_columns(
                    [grid_text(cell) for cell in hwp_grid(child)[0]]) is not None]
                sections = (dict(zip((child["index"] for child in regimen_tables), myeloma_sections))
                            if len(myeloma_sections) == len(regimen_tables) else {})
                for child in children:
                    inner = hwp_grid(child)
                    headers = [compact(grid_text(cell)) for cell in inner[0]]
                    regimen_col = header_columns(headers)
                    if regimen_col is None:
                        failures.append({"kind": "source_range", "locator": {**locator, "child": child["index"]},
                                         "reason": "각주 상자 또는 항암요법 행 외 중첩 표"})
                        continue
                    own_notes = structured_notes(context, locator, children)
                    child_scope = [*scope, sections[child["index"]]] if child["index"] in sections else scope
                    merged = {}
                    for number, cells in enumerate(inner[1:], 1):
                        fields = [grid_text(cell) for cell in cells]
                        serial, regimen = fields[0], fields[regimen_col]
                        printed_serial = serial
                        cue = SERIAL_MARK.search(serial)
                        if cue and compact(cue[1]) == action:
                            serial = fields[0] = serial[:cue.start()].strip()
                        where = {**locator, "child": child["index"], "container": child.get("containerPath"),
                                 "row": number, "cells": [
                            {"row": cell["row"], "col": cell["col"], "row_span": cell.get("rowSpan", 1),
                             "col_span": cell.get("colSpan", 1)} if cell else None for cell in cells
                        ]}
                        if action == "신설" and "주요암종" in headers and cells[0] and cells[0]["row"] in merged:
                            first_row = merged[cells[0]["row"]]
                            more = [field if field != prior else "" for field, prior in
                                    zip(fields, first_row["fields"], strict=True)]
                            first_row.setdefault("continuations", []).append({"fields": more, "locator": where})
                            first_row["locator"].setdefault("continuations", []).append(where)
                            continue
                        if not NUMBER.fullmatch(serial) or not regimen:
                            kind = {"kind": "omission_marker"} if all(OMISSION.fullmatch(field) for field in fields) else {}
                            failures.append({**kind, "locator": where, "heading": heading, "family": family, "action": action,
                                             "regimen": regimen, "serial": printed_serial, "fields": fields,
                                             "headers": headers, "scope": child_scope,
                                             "reason": "개정 행의 연번 또는 요법을 확인할 수 없음"})
                            continue
                        proposal = {"serial": serial, "heading": heading, "family": family, "scope": child_scope,
                                    "headers": headers, "fields": fields, "locator": where,
                                    "action": action, "regimen": regimen, "notes": own_notes}
                        if cue:
                            proposal["locator"]["printed_serial"] = printed_serial
                        proposals.append(proposal)
                        merged[number] = proposal
            if not proposals:
                text = grid_text(content)
                kind = {"kind": "structural_edit"} if (
                    action == "삭제" and not children and DELETE_MARK.search(text)
                    and (text.startswith("[투여대상") or text.startswith("아래에 언급되지 않은 1군 항암제"))
                ) else {}
                failures.append({**kind, "locator": locator, "heading": heading, "family": family, "action": action,
                                 "source_text": text, "nested_tables": [child["index"] for child in children],
                                 "reason": "원문을 개별 항암요법 행으로 배치할 수 없음"})
            drafts.extend(proposals)
    return drafts, failures


def structured_notes(text, locator, children):
    output = []
    for line, value in enumerate(text.splitlines(), 1):
        if match := FOOTNOTE_START.match(value):
            output.append(footnote(match[1] or "*", value, {**locator, "line": line}))
        elif output:
            output[-1]["text"] += "\n" + value
    boxes = [child for child in children if child["rows"] == 1 and child["cols"] == 1
             and child.get("containerPath")]
    if output and len(boxes) == 1:
        box = boxes[0]
        box_text = grid_text(box["cells"][0])
        institutions = [(note, clause) for note in output if (clause := INSTITUTION_CLAUSE.search(note["text"]))
                        and "급여인정기관:다음의" in compact(clause[0])
                        and compact(box_text).startswith("〈다음〉")]
        if len(institutions) == 1:
            note, clause = institutions[0]
            end = clause.end()
            note["text"] = note["text"][:end] + box_text + "\n" + note["text"][end:]
        elif not institutions and "다음과 같음" in output[-1]["text"]:
            note = output[-1]
            note["text"] += "\n" + box_text
        else:
            return output
        note["locator"]["nested"] = {"child": box["index"], "container": box["containerPath"],
                                     "row": 0, "col": 0}
    return output


def read_attachment(root, attachment):
    path = root / attachment["file"]
    if sha256(path.read_bytes()) != attachment["sha256"]:
        raise ValueError("첨부 SHA-256이 일치하지 않습니다")
    return _rhwp_json(path, "export-tables")["tables"]


def proposal_payloads(proposals):
    return [
        {key: value for key, value in row.items() if key not in {"locator", "notes", "continuations"}}
        | {"notes": [(note["label"], compact(note["text"])) for note in row.get("notes", ())],
           "continuations": [entry["fields"] for entry in row.get("continuations", ())]}
        for row in proposals
    ]


def reclassified_regimens(tables, proposals, artifact):
    """Use the 2025-256 before/after tables to identify rows in its reorganized annex."""
    by_family = defaultdict(list)
    for proposal in proposals:
        if proposal["action"] == "변경":
            by_family[proposal["family"]].append(proposal)
    revisions, matched = [], set()
    for table in tables:
        grid = hwp_grid(table)
        if [compact(grid_text(cell)) for cell in grid[0]] != ["개정전", "개정후"]:
            continue
        before, after = grid[1]
        heading, *old_tables = before["nested"]
        heading_row = [grid_text(cell) for cell in hwp_grid(heading)[0]]
        if len(heading_row) != 2 or not NUMBER.fullmatch(heading_row[0]):
            continue
        family = disease_heading(heading_row[1])
        new_rows = by_family[family]
        comparison_tables = [(child, [compact(grid_text(c)) for c in hwp_grid(child)[0]])
                             for child in old_tables]
        if not new_rows:
            continue
        legend = next((line.strip() for line in grid_text(after).splitlines()
                       if compact(line).startswith("※투여요법:")), "")
        legend = re.sub(r"\s*<추\s*가>\s*$", "", legend)
        melanoma = family == "악성흑색종"
        for old_table, headers in comparison_tables:
            if header_columns(headers) == 1:
                revisions.extend(reclassified_table(table, old_table, new_rows, headers, family,
                                                    heading_row[1], legend, melanoma, artifact, matched))
    return [*revisions, *(row for row in proposals if id(row) not in matched)]


def reclassified_table(table, old_table, new_rows, headers, family, heading, legend, melanoma, artifact, matched):
    revisions = []
    for row_number, (serial_cell, regimen_cell, *_) in enumerate(hwp_grid(old_table)[1:], 1):
        if not serial_cell or serial_cell["row"] != row_number:
            continue
        serial, printed = grid_text(serial_cell), grid_text(regimen_cell)
        locator = {"artifact": artifact, "section": table["section"], "table": table["index"],
                   "outer_row": 1, "column": 0, "child": old_table["index"], "row": row_number}
        old = {"serial": serial, "regimen": DELETE_MARK.sub("", CHANGE_MARK.sub("", printed)),
               "headers": headers}
        if DELETE_MARK.search(printed):
            revisions.append({**old, "prior_row": old, "family": family, "heading": heading,
                              "action": "삭제", "locator": locator, "scope": [],
                              "fields": [serial, printed], "notes": []})
            continue
        moved = len(headers) > 2
        if melanoma and not moved and not CHANGE_MARK.search(printed):
            continue
        identity = comparison_identity(old["regimen"])
        candidates = [row for row in new_rows if id(row) not in matched
                      and (melanoma or moved or row["serial"] == serial)
                      and (comparison_identity(row["regimen"]) == identity
                           or (not melanoma and comparison_identity(
                               re.sub(r"\(IT\)", "", row["regimen"])) == identity))]
        groups = {row["locator"]["cells"][0]["row"] for row in candidates}
        if len(groups) != 1:
            continue
        new, *tail = candidates
        matched.update(map(id, candidates))
        continuations = [{"fields": [field if field != first else "" for field, first in
                                     zip(row["fields"], new["fields"], strict=True)],
                          "locator": row["locator"]} for row in tail]
        revisions.append({**new, "prior_row": old, "layout_only": moved, "continuations": continuations,
                          "locator": {**new["locator"], "comparison_before": locator,
                                      **({"continuations": [row["locator"] for row in tail]} if tail else {})},
                          "stage_heading": "\n".join([*new["scope"], *([legend] if legend else [])])})
    return revisions


ACTION_COUNTS = re.compile(
    r"(신설|변경|삭제)\s*:?\s*(\d+)\s*항목(?:[\sㆍ·․･・(]*(\d+)\s*(?:개\s*)?요법)?"
)


def notice_evidence(raw_dir, notice):
    from pypdf import PdfReader

    counts = {action: {"items": None, "regimens": None, "locators": {}}
              for action in ("신설", "변경", "삭제")}
    evidence = {}
    issued = notice.get("issued")
    for attachment in sorted(notice["attachments"], key=lambda file: file["role"] != "amendment"):
        if attachment.get("format") != "pdf" or attachment["role"] not in {"amendment", "full"}:
            continue
        path = raw_dir / attachment["file"]
        if sha256(path.read_bytes()) != attachment["sha256"]:
            continue
        pages = PdfReader(path).pages
        first = pages[0].extract_text() or ""
        locator = {"artifact": attachment["file"], "page": 1, "sha256": attachment["sha256"]}
        if attachment["role"] == "full":
            date_match = re.search(r"(20\d{2}년\s*\d+월\s*\d+일)\s*건강보험심사평가원장", first)
            if date_match and notice_no(first) == notice["notice_no"]:
                issued = first_date(date_match[1])
                evidence["issued_locator"] = locator
            if f"{notice['effective_dates'][0]}" == first_date(
                (first.split("시행일", 1)[-1] if "시행일" in first else "")
            ):
                evidence["effective_locator"] = locator
        for number, page in enumerate(pages, 1):
            page_text = first if number == 1 else page.extract_text() or ""
            if re.match(r"^\s*(?:신\s*설|변\s*경|삭\s*제|변\s*경\s*대\s*비\s*표)\s*\n", page_text):
                break
            for line in page_text.splitlines():

                if not (re.match(r"^\s*[○⃞□]?\s*(신설|변경|삭제)\s*:", line)
                        or re.search(r"총\s*\d+\s*항목", line) and not re.match(r"^\s*\d+\)", line)):
                    continue
                for action, items, regimens in ACTION_COUNTS.findall(line):
                    for unit, amount in (("items", items), ("regimens", regimens)):
                        if amount and counts[action][unit] is None:
                            where = {**locator, "page": number}
                            counts[action][unit] = int(amount)
                            counts[action]["locators"][unit] = where
                            if attachment["role"] == "amendment":
                                evidence.setdefault("summary_locator", where)
    return issued, counts, evidence


def supplement_myeloma_notes(raw_dir, notice, proposals):
    if notice["id"] != "45656":
        return
    import pdfplumber

    full_pdf = next((file for file in notice["attachments"]
                     if file["role"] == "full" and file.get("format") == "pdf"), None)
    if not full_pdf:
        return
    path = raw_dir / full_pdf["file"]
    if not path.exists() or sha256(path.read_bytes()) != full_pdf["sha256"]:
        return
    with pdfplumber.open(path) as doc:
        if len(doc.pages) < 5:
            return
        lines = (doc.pages[4].extract_text() or "").splitlines()
    split = next((i for i, line in enumerate(lines) if section_name(line) == "이전치료에실패한경우"), None)
    if split is None:
        return
    for section, section_lines, offset in [
        ("새로이진단된다발골수종", lines[:split], 0),
        ("이전치료에실패한경우", lines[split:], split),
    ]:
        locator = {"artifact": full_pdf["file"], "page": 5, "sha256": full_pdf["sha256"]}
        notes = [note for note in structured_notes("\n".join(section_lines), locator, [])
                 if CHANGE_MARK.search(note["text"]) and "daratumumab(iv)" in compact(note["text"])]
        for note in notes:
            note["locator"]["line"] += offset
            note["text"] = CHANGE_MARK.sub("", note["text"])
        for proposal in proposals:
            if (proposal["action"] == "변경" and proposal["family"] == "다발골수종"
                    and section in map(section_name, proposal["scope"])
                    and not proposal["notes"] and notes):
                proposal.update(notes=notes, scoped_pdf_note=True)


def comparison_identity(regimen):
    name = re.sub(r"\s*\((?:개정\s*)?제\s*\d{4}-\d+호:[^)]+\)\s*$", "", regimen)
    return regimen_identity(name).replace("·", "-").replace("5-fu", "fluorouracil")
