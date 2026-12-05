import re
from collections import Counter, defaultdict

from drug_criteria.contracts.hira_records import date_provenance, sha256
from drug_criteria.parsing.hira_onc import (
    CHAPTER,
    FOOTNOTE_START,
    NUMBER,
    clean,
    compact,
    footnote,
    header_columns,
    row_key,
    row_labels,
)
from drug_criteria.parsing.hira_onc_history import COMPILATION, COMPILATION_URL, compilation_history


def pdf_fields(table, raw_rows, row_index, *, text_cleaner=clean):
    anchors = table.rows
    header_boxes = anchors[0].cells
    row_top = min(box[1] for box in anchors[row_index].cells if box)
    fields, provenance = [], []
    for column, box in enumerate(anchors[row_index].cells):
        anchor_row, anchor_col = row_index, column
        if box is None and header_boxes[column]:
            x = (header_boxes[column][0] + header_boxes[column][2]) / 2
            for prior in range(row_index, 0, -1):
                found = next(((col, candidate) for col, candidate in enumerate(anchors[prior].cells)
                              if candidate and candidate[0] < x < candidate[2]
                              and candidate[1] <= row_top + 0.5 < candidate[3]), None)
                if found:
                    anchor_row, (anchor_col, box) = prior, found
                    break
        fields.append(text_cleaner(raw_rows[anchor_row][anchor_col] or ""))
        if box:
            provenance.append({"col": column, "anchor_row": anchor_row, "anchor_col": anchor_col,
                               "bbox": [round(value, 2) for value in box]})
    return fields, provenance


def outside_lines(page, tables, *, text_cleaner=clean):
    for line in page.crop((45, 54, 495, 690)).extract_text_lines():
        x, y = line["x0"], line["top"]
        if not any(table.bbox[0] - 1 <= x <= table.bbox[2]
                   and table.bbox[1] <= y < table.bbox[3] for table in tables):
            chars = line["chars"]
            yield x, y, text_cleaner(line["text"]), max(c["size"] for c in chars), any(
                "Bold" in c["fontname"] for c in chars)


def pdf_tables(page):

    horizontal = [e for e in page.horizontal_edges if e["width"] >= 3]
    vertical = [e for e in page.vertical_edges if e["height"] >= 3]
    wide = defaultdict(set)
    for edge in horizontal:
        if edge["width"] >= 95:
            left, right = edge["x0"], edge["x1"]
            key = next((pair for pair in wide if abs(pair[0] - left) <= 2 and abs(pair[1] - right) <= 2),
                       (left, right))
            wide[key].add(round(edge["top"], 2))
    for (left, right), tops in wide.items():
        ordered = sorted(tops)
        for top, bottom in zip(ordered, ordered[1:]):
            if any(left + 3 < e["x0"] < right - 3 and e["top"] <= top + 2
                   and e["bottom"] >= bottom - 2 for e in vertical):
                for x in (left, right):
                    vertical.append({"object_type": "line", "orientation": "v", "x0": x, "x1": x,
                                     "top": top, "bottom": bottom, "height": bottom - top, "width": 0})
    return sorted(page.find_tables({
        "horizontal_strategy": "explicit", "vertical_strategy": "explicit",
        "explicit_horizontal_lines": horizontal, "explicit_vertical_lines": vertical,
    }), key=lambda table: (table.bbox[1], table.bbox[0])) if len(horizontal) > 1 and len(vertical) > 1 else []


def pdf_baseline(path, *, verbatim=False):
    try:
        import pdfplumber
    except ImportError as exc:
        raise ValueError("편람 PDF 표 추출에는 pdfplumber 0.11.9이 필요합니다") from exc
    text_cleaner = str.strip if verbatim else clean
    drafts, failures = [], []
    notes_by_path = defaultdict(list)
    tumor, tumor_title, detail, stage = "", "", "", ""
    open_note = None
    with pdfplumber.open(path) as doc:
        history = compilation_history(path)["2025-210"]
        effective, = history["effective_dates"]
        issued = history["issued"]
        start, end = regimen_pages(path)
        page_count = len(doc.pages)
        for page_index in range(start, end):
            page = doc.pages[page_index]
            page_no = page_index + 1
            tables = pdf_tables(page)
            lines = list(outside_lines(page, tables, text_cleaner=text_cleaner))
            events = [(y, "line", (x, text, size, bold)) for x, y, text, size, bold in lines]
            events.extend((table.bbox[1], "table", (number, table)) for number, table in enumerate(tables, 1))
            for y, kind, entry in sorted(events, key=lambda event: (event[0], event[1])):
                if kind == "line":
                    x, text, size, bold = entry
                    heading = re.match(r"^(\d+(?:\s*[-–]\s*\d+)?)\s+(.+)", text)
                    if 62 <= x <= 77 and size >= 13 and bold and (heading or NUMBER.fullmatch(text)):
                        title = heading[2] if heading else " ".join(
                            value for left, top, value, height, weight in lines
                            if 118 < left < 132 and abs(top - y) < 11 and height >= 11.5 and weight
                        )
                        if title:
                            tumor = re.sub(r"\s+", "", heading[1] if heading else text)
                            tumor_title = tumor + ". " + title
                            detail, stage, open_note = "", "", None
                    elif bold and x < 66 and size >= 11.5 and re.match(r"^\d+\.", text):
                        detail, stage, open_note = text, "", None
                    elif (bold and 68 < x < 78 and size >= 10.5 and re.match(r"^[가-하]\.\s*", text)):
                        stage, open_note = text, None
                    elif (detail.startswith("[") and 68 < x < 78 and size >= 9.5
                          and re.match(r"^\d+\.\s*(?:새로이 진단된|이전 치료에 실패한)", text)):
                        stage, open_note = text, None
                    elif text.startswith("[") and "명시" in text and "항암요법" in text:
                        detail, stage, open_note = text, "", None
                    elif match := FOOTNOTE_START.match(text):
                        path_key = (tumor, detail, stage)
                        open_note = footnote(match[1] or "*", text, {"page": page_no, "y": round(y, 2)})
                        notes_by_path[path_key].append(open_note)
                    elif open_note:
                        open_note["text"] += "\n" + text
                    continue

                open_note = None
                number, table = entry
                matrix = table.extract()
                headers = [text_cleaner((text or "").replace("\n", "")) for text in matrix[0]]
                regimen_col = header_columns(headers)
                locator = {"artifact": COMPILATION, "page": page_no, "table": number,
                           "bbox": [round(value, 2) for value in table.bbox]}
                if regimen_col is None or not tumor or table.bbox[0] > 66:
                    failures.append({"id": f"편람:{page_no}:{number}", "locator": locator,
                                     "reason": "보조 표 또는 항암요법 행 스키마 외 표"})
                    continue
                path_parts = [*CHAPTER, tumor_title, *filter(None, (detail, stage))]
                carried = {}
                for row in range(1, len(matrix)):
                    fields, cells = pdf_fields(table, matrix, row, text_cleaner=text_cleaner)
                    if row == 1 and drafts:
                        carried = cross_page_categories(drafts[-1], path_parts, headers, fields, cells, locator)
                    for cell in cells:
                        col = cell["col"]
                        if cell["anchor_row"] == 1 and col in carried and not fields[col]:
                            fields[col], cell["continued_from"] = carried[col]
                    row_locator = {**locator, "row": row, "cells": cells}
                    serial = fields[0].splitlines()[0] if fields[0] else ""
                    preceding = drafts[-1] if drafts else None
                    if preceding and preceding["path"] == path_parts and preceding["headers"] == headers:
                        prev = preceding["locator"]
                        inside_merge = (
                            cells and cells[0]["col"] == 0 and cells[0]["anchor_row"] == prev["row"]
                            and prev["page"] == page_no and prev["table"] == number and prev["row"] < row
                        )
                        page_continuation = (
                            not serial and row == 1 and number == 1 and prev["page"] == page_no - 1
                            and table.bbox[1] < 108 and prev["bbox"][3] > 640 and any(fields[1:])
                        )
                        if inside_merge or page_continuation:
                            more = [value if value != old else "" for value, old in zip(fields, preceding["fields"], strict=True)]
                            preceding.setdefault("continuations", []).append({"fields": more, "locator": row_locator})
                            prev.setdefault("continuations", []).append({
                                "page": page_no, "table": number, "row": row, "cells": cells,
                            })
                            continue
                    if not NUMBER.fullmatch(serial) or not fields[regimen_col]:
                        failures.append({"id": f"편람:{page_no}:{number}:{row}", "locator": row_locator,
                                         "reason": "연번 또는 항암요법이 비어 있거나 연속 셀 분리 필요"})
                        continue
                    drafts.append({"serial": serial, "tumor": tumor, "path": path_parts, "headers": headers,
                                   "fields": fields, "regimen": fields[regimen_col], "locator": row_locator,
                                   "stage_heading": stage, "notes_key": (tumor, detail, stage)})

            page.close()

    counts = Counter(row_key(row["tumor"], row["path"], row["serial"]) for row in drafts)
    unique = []
    for draft in drafts:
        key = row_key(draft["tumor"], draft["path"], draft["serial"])
        if counts[key] > 1:
            failures.append({"id": key, "locator": draft["locator"], "reason": "같은 경로에서 연번 중복"})
            continue
        referenced = row_labels(
            field for row in [draft, *draft.get("continuations", [])] for field in row["fields"]
        )
        scope = draft.pop("notes_key")
        candidates = notes_by_path[scope]
        page_no = draft["locator"]["page"]
        matched = []
        for label in sorted(referenced):
            matches = [note for note in candidates if note["label"] == label]
            if not matches:
                siblings = [note for key, notes in notes_by_path.items() if key[:2] == scope[:2]
                            for note in notes if note["label"] == label]
                if len(siblings) == 1:
                    matches = siblings
            if not matches:
                chapter = [note for key, notes in notes_by_path.items() if key[0] == scope[0]
                           for note in notes if note["label"] == label]
                if len(chapter) == 1:
                    matches = chapter
            if matches:
                matched.append(min(matches, key=lambda note: (
                    abs(note["locator"]["page"] - page_no), note["locator"]["page"] < page_no
                )))
        draft["notes"] = matched
        draft["unresolved"] = sorted(referenced - {note["label"] for note in matched})
        if draft["unresolved"]:
            failures.append({"id": key, "locator": draft["locator"], "labels": draft["unresolved"],
                             "reason": "같은 절의 각주 정의를 자동 연결하지 못함"})
        unique.append(draft)

    failures.extend({"id": "편람", "locator": {"artifact": COMPILATION, "pages": [first, last]},
                     "reason": "항암요법 행 범위 외 원문 또는 서식"}
                    for first, last in ((1, start), (end + 1, page_count)))
    src = {"publisher": "건강보험심사평가원", "notice_no": "2025-210", **date_provenance(issued),
           "baseline_as_of": effective, "baseline_missing": True,
           "url": COMPILATION_URL, "attachment_sha256": sha256(path.read_bytes())}
    return unique, failures, src, effective


def cross_page_categories(previous, path, headers, fields, cells, locator):
    anchor = previous["locator"]
    if (previous["path"] != path or previous["headers"] != headers or locator["table"] != 1
            or anchor["page"] != locator["page"] - 1 or anchor["bbox"][3] <= 640 or locator["bbox"][1] >= 108):
        return {}
    outputs = {}
    for cell in cells:
        col = cell["col"]
        if (compact(headers[col]) in {"주요암종", "대상질환"} and not fields[col]
                and previous["fields"][col] and cell["bbox"][3] - cell["bbox"][1] > 100):
            origin = next(item for item in anchor["cells"] if item["col"] == col)
            outputs[col] = (previous["fields"][col], origin.get("continued_from", {
                "page": anchor["page"], "table": anchor["table"], "cell": origin,
            }))
    return outputs


def regimen_pages(path):
    start = None
    from pypdf import PdfReader

    for index, page in enumerate(PdfReader(path).pages):
        headings = {line.strip() for line in (page.extract_text() or "").splitlines()}
        if "주요 암종별 항암요법" in headings:
            start = index
        if start is not None and "항암면역요법제" in headings and index > start:
            return start, index
    raise ValueError("편람의 주요 암종별 항암요법 페이지 범위를 찾을 수 없습니다")


def onc_tumor_contents(path):
    from pypdf import PdfReader

    contents = PdfReader(path).pages[33].extract_text() or ""
    return {number: " ".join(title.split()) for number, title in re.findall(
        r"(?m)^(\d+(?:-\d+)?)\.\s+([^·]+?)\s*·+\s*\d+\s*$", contents
    )}


ONC_SECTIONS = (
    ("항암 일반원칙", "항암요법의 투여기준", (36, 54), (41, 80)),
    ("항암 일반원칙", "항암요법의 투여주기", (41, 80), (41, 512)),
    ("항암 일반원칙", "항암요법의 투여용량", (41, 512), (41, 690)),
    ("항암 일반원칙", "허가 또는 신고범위 초과 항암요법 사용 승인에 관한 기준 및 절차", (42, 54), (44, 690)),
    ("항암 일반원칙", "항암요법 요양급여 신청서식", (45, 54), (47, 690)),
    ("항암 일반원칙", "허가초과 항암요법 사용 내역", (48, 54), (49, 690)),
    ("항암요법", "항암면역요법제", (200, 54), (200, 690)),
    ("암성 통증 치료제", "성인 암성 통증의 약물요법", (216, 54), (217, 346)),
    ("성인 암성 통증의 약물요법", "투여약제", (217, 346), (225, 72)),
    ("성인 암성 통증의 약물요법", "진통보조제", (225, 72), (225, 690)),
    ("기타 약제", "G-CSF 주사제", (230, 54), (234, 690)),
    ("기타 약제", "zoledronic acid 주사제", (235, 54), (235, 690)),
    ("기타 약제", "denosumab 주사제", (236, 54), (236, 690)),
    ("기타 약제", "sodium thiosulfate 주사제", (237, 54), (237, 690)),
    ("기타 약제", "dexrazoxane 주사제", (238, 54), (238, 690)),
)


ONC_LINK_SECTIONS = (
    ("항암요법", "항암요법", 34, 34),
    ("항암요법", "일반원칙", 36, 36),
    ("항암요법", "주요 암종별 항암요법", 50, 50),
    ("항구토제", "항구토제", 202, 202),
    ("항구토제", "일반원칙", 204, 204),
    ("항구토제", "항암제들의 구토 유발 가능성 정도", 205, 207),
    ("항구토제", "항구토제 투여기준", 208, 211),
    ("항구토제 투여기준", "Parenteral Chemotherapy", 208, 210),
    ("항구토제 투여기준", "Oral chemotherapy", 211, 211),
    ("항구토제", "특수 상황에서의 권고사항", 212, 212),
    ("특수 상황에서의 권고사항", "방사선요법 시 항구토제 투여기준", 212, 212),
    ("특수 상황에서의 권고사항", "그 외 특수상황에서의 권고사항", 212, 212),
    ("암성 통증 치료제", "암성 통증 치료제", 214, 214),
    ("성인 암성 통증의 약물요법", "사용원칙", 216, 217),
    ("성인 암성 통증의 약물요법", "마약성 진통제", 217, 223),
    ("성인 암성 통증의 약물요법", "비마약성 진통제", 223, 225),
    ("암성 통증 치료제", "소아 암성 통증의 약물요법", 226, 227),
    ("기타 약제", "기타 약제", 228, 228),
    ("별첨", "삭제사항 정리", 240, 260),
    ("별첨", "2군 항암제 색인", 261, 264),
)


ONC_SECTION_PARENTS = {
    "항암 일반원칙": ("항암요법",),
    "항구토제 투여기준": ("항구토제",),
    "특수 상황에서의 권고사항": ("항구토제",),
    "성인 암성 통증의 약물요법": ("암성 통증 치료제",),
}


ONC_SECTION_ALIASES = {
    "항암요법의 투여기준": "항암요법에 사용되는 약제 투여기준",
    "항암제들의 구토 유발 가능성 정도": "항암제들 구토 유발 가능성 정도",
    "zoledronic acid 주사제": "zoledronic acid 주사제(품명: 조메타레디주 등)",
    "denosumab 주사제": "denosumab 주사제(품명: 엑스지바주 등)",
    "sodium thiosulfate 주사제": "sodium thiosulfate 주사제(품명: 아메톡스주 25%)",
    "dexrazoxane 주사제": "dexrazoxane 주사제(품명: 카디옥산주)",
}


def onc_book_sections(path):
    import pdfplumber

    with pdfplumber.open(path) as doc:
        for section, title, (first, top), (last, bottom) in ONC_SECTIONS:
            paragraphs = []
            for number in range(first, last + 1):
                page = doc.pages[number - 1]
                lower = top if number == first else 54
                upper = bottom if number == last else 690
                lines = page.crop((45, lower, 495, upper)).extract_text_lines()
                if lines:
                    paragraphs.append("\n".join(line["text"] for line in lines))
                page.close()
            body = "\n\n".join(paragraphs)
            if not body:
                raise ValueError(f"항암 편람 본문을 찾을 수 없습니다 ({first}~{last}쪽)")
            yield section, title, body, first, last
