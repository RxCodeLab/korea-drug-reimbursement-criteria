import re
from datetime import date


DATE = r"((?:19|20)\d{2})\s*[.년/-]\s*(\d{1,2})\s*[.월/-]\s*(\d{1,2})\s*[.일]?"


NOTICE = r"(?:제\s*)?(\d{4}\s*[-–]\s*\d+)\s*호?"


def dates(text):
    result = []
    for groups in re.findall(DATE, text):
        try:
            result.append(date(*map(int, groups)).strftime("%Y%m%d"))
        except ValueError:
            continue
    return result


def first_date(text):
    return next(iter(dates(text)), None)


def notice_no(text):
    match = re.search(NOTICE, text)
    if not match:
        return None
    year, serial = re.split(r"\s*[-–]\s*", match[1])
    return f"{year}-{int(serial)}"
