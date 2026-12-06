import re

from drug_criteria.parsing.hira_dates import dates, first_date, notice_no


COMPILATION = "onc/compilation-2025-210.pdf"


COMPILATION_URL = "https://www.hira.or.kr/ebooksc/2026/01/BZ202601052750163.pdf"
ONC_DIGEST = "d4a163ccfc10bcbd339aca5fe07863011d4ecab3dabd8e78e807cb91a1e8cc53"


def compilation_history(path):
    from pypdf import PdfReader

    history = {}
    reader = PdfReader(path)
    for page_no, page in enumerate(reader.pages[:8], 1):
        for line in (page.extract_text() or "").splitlines():
            row = re.match(r"^(?:제정|개정)\s+(.+?)\s+공고\s+(.+?)\((.+)\)", line)
            if row:
                issued = first_date(row[1])
                number = notice_no(row[2])
                effective = sorted(set(dates(row[3])))
                if issued and number and effective:
                    history[number] = {"issued": issued, "effective_dates": effective, "page": page_no}
    if "2025-210" not in history:
        raise ValueError("항암요법 편람에서 공고 연혁을 찾을 수 없습니다")
    return history
