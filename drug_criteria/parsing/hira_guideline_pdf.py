import re

import pdfplumber


GUIDELINE_BOOK = "books/guideline-2026.pdf"
GUIDELINE_URL = "https://www.hira.or.kr/ebooksc/2026/08/BZ202608113877543.pdf"
GUIDELINE_DIGEST = "7186498855e2fafebde0dde9cd141af10f106e0ebfff5d31b11d59eed9d8c0f0"
GUIDELINE_TITLE = "요양급여의 적용기준 및 방법에 관한 세부사항과 심사지침"
GUIDELINE_SECTIONS = {
    1461: "제1장 기본진료료",
    1465: "제2장 검사료",
    1477: "제3장 영상진단 및 방사선치료료",
    1493: "제5장 주사료",
    1497: "제6장 마취료",
    1501: "제7장 이학요법료",
    1509: "제8장 정신요법료",
    1511: "제9장 처치 및 수술료 등",
    1529: "제10장 치과 처치･수술료",
    1533: "제13장･제14장 한방 검사･시술 및 처치료",
    1535: "질병군",
    1539: "치료재료",
    1545: "요양병원",
}
GUIDELINE_END = re.compile(r"진료분\s*부터\s*적용\s*\)\s*$")
GUIDELINE_HEADERS = {("항목", "제목", "내용"), ("제목", "내용"), ("연번", "제목", "내용")}


def guideline_book_items(path):
    rows, unplaced = [], []
    section = ""
    previous = None
    with pdfplumber.open(path) as pdf:
        for number in range(1461, 1547):
            page = pdf.pages[number - 1]
            if number in GUIDELINE_SECTIONS:
                section, previous = GUIDELINE_SECTIONS[number], None
            tables = []
            for table in page.find_tables():
                cells = table.extract()
                heads = tuple(re.sub(r"\s+", "", value or "") for value in cells[0])
                if heads in GUIDELINE_HEADERS:
                    tables.append((table, cells))
            if not tables and number not in GUIDELINE_SECTIONS and page.chars:
                unplaced.append(number)
                if previous and not GUIDELINE_END.search(previous["body"]):
                    previous["incomplete"] = True
                previous = None
            for table, cells in tables:
                for index, values in enumerate(cells[1:], 1):
                    item, title, body = (["", *values] if len(values) == 2 else values)
                    if not body or not body.strip():
                        continue
                    continued_title = (
                        index == 1 and len(values) == 3 and item == "" and previous is not None
                        and previous["last_page"] == number - 1 and not GUIDELINE_END.search(previous["body"])
                    )
                    if title and title.strip() and not continued_title:
                        previous = {
                            "item": (item or "").strip(),
                            "title": " ".join(title.split()),
                            "body": body.strip(),
                            "section": section,
                            "page": number,
                            "last_page": number,
                            "row": index,
                        }
                        rows.append(previous)
                    elif previous is not None:
                        if continued_title and title:
                            previous["title"] += " " + " ".join(title.split())
                        previous["body"] += "\n" + body.strip()
                        previous["last_page"] = number
                    else:
                        unplaced.append(number)
            page.close()
    return [row for row in rows if not row.get("incomplete")], unplaced
