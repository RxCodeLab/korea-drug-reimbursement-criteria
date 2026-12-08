import re
from datetime import date
from html.parser import HTMLParser

from drug_criteria.contracts.hira_records import sha256
from drug_criteria.parsing.documents import ExtractionError, extract_document
from drug_criteria.parsing.hira_dates import first_date, notice_no


GUIDE_DATE = r"(?:(?:19|20)\d{2}|['’‘′]\s*\d{2})\s*[.년/-]\s*\d{1,2}\s*[.월/-]\s*\d{1,2}\s*[.일]?"


DATE_LABEL = r"(?:시행일(?:자)?|적용일(?:자)?)"


START_WORDS = r"(?:시행|(?:진료분\s*)?부터(?:\s*적용)?)"


BLOCK = {"br", "div", "p", "li", "table", "tr", "ul", "ol"}


PARENT = re.compile(r"보건복지부(?:장관)?\s*고시\s*(?:제\s*)?\d{4}\s*[-–]\s*\d+\s*호")


ACTION = re.compile(r"(?m)^\s*(?:[■□○]\s*)?심사지침\s*(신설|개정|변경|삭제)\s*(?:전체\s*내용|내용)")


REPLACEMENT = re.compile(r"(?m)^[^\S\n]*(?:[■□○◈☞※]\s*|(?=해당\s+심사지침))"
                         r"[^\n]*?(?:변경|개정)되었[^\n]*")


RETIREMENT = re.compile(r"(?m)^[^\S\n]*(?:[■□○◈☞※]\s*)?(?:해당\s+)?심사지침[^\n]*"
                        r"(?:삭제|폐지)(?:되었|됨|한다)[^\n]*")


DELETION_BANNER = re.compile(r"\A\s*☞\s*삭\s*제\s*$", re.M)


SEPARATOR = re.compile(r"(?m)^[^\S\n]*(?:={5,}|-{5,})[^\S\n]*$")


def deletion_banner(body):
    if not DELETION_BANNER.match(body):
        return None
    separator = SEPARATOR.search(body)
    head = body[:separator.start()] if separator else body
    for index, line in enumerate(head.splitlines()):
        number, effective = notice_no(line), guideline_date(line)
        if "공고" in line and number and effective:
            return {"notice_no": number, "effective": effective, "line": index + 1,
                    "content": body[separator.end():].strip() if separator else ""}
    return None


EFFECTIVE_HEADER = re.compile(r"(?m)^\s*(?:[■□○]\s*)?(?:신설|개정|변경|삭제)\s*공고번호\s*\(시행일자\)")


class GuidelineBody(HTMLParser):
    def __init__(self, html):
        super().__init__()
        self.text = []
        self.hrefs = []
        self.depth = 0
        self.found = False
        self.ignored = 0
        self.feed(html)

    def handle_starttag(self, tag, attributes):
        attrs = dict(attributes)
        if tag == "div":
            if self.depth:
                self.depth += 1
            elif not self.found and "view" in (attrs.get("class") or "").split():
                self.depth = 1
                self.found = True
        if self.depth:
            if tag in {"script", "style"}:
                self.ignored += 1
            if tag in BLOCK:
                self.text.append("\n")
            if tag == "a" and attrs.get("href"):
                self.hrefs.append(attrs["href"])

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)
        self.handle_endtag(tag)

    def handle_endtag(self, tag):
        if self.depth:
            if tag in {"td", "th"}:
                self.text.append("\t")
            if tag in BLOCK:
                self.text.append("\n")
            if tag in {"script", "style"}:
                self.ignored -= 1
            if tag == "div":
                self.depth -= 1

    def handle_data(self, data):
        if self.depth and not self.ignored:
            self.text.append(data)

    def body(self):
        text = "".join(self.text).replace("\ufeff", "").replace("\u200b", "")
        lines = [re.sub(r"[^\S\t]+", " ", line).strip() for line in text.splitlines()]
        return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()


def guideline_date(text):
    match = re.search(GUIDE_DATE, text)
    if not match:
        return None
    value = match[0]
    if value[0] in "'’‘′":
        year, month, day = (int(part) for part in re.findall(r"\d+", value))
        year += 1900 if year >= 70 else 2000
        try:
            return date(year, month, day).strftime("%Y%m%d")
        except ValueError:
            return None
    return first_date(value)


def effective_date(body, reference, announcement_dates=()):
    own_notice = notice_no(reference)
    history = re.search(r"(?m)^\s*(?:[■□○◈☞※]\s*)?\(?\s*(?:변경|개정)\s*전(?:\b|심사지침|공고)", body)
    current_text = body[:history.start()] if history else body
    current_text = REPLACEMENT.sub("", RETIREMENT.sub("", current_text))
    if own_notice:
        year, number = own_notice.split("-")
        matched = re.findall(
            rf"공고\s*(?:제\s*)?{year}\s*[-–]\s*{number}(?!\d)\s*호?[^\n]{{0,28}}?({GUIDE_DATE})"
            rf"\s*\.?\s*{START_WORDS}",
            current_text,
        )
        match_dates = {value for raw in matched if (value := guideline_date(raw))}
        if len(match_dates) == 1:
            return match_dates.pop(), "관련근거와 일치하는 본문 시행일자"
        if len(match_dates) > 1:
            return None, None
    heading = EFFECTIVE_HEADER.search(current_text)
    if heading:
        line = next((part.strip() for part in current_text[heading.end():].splitlines() if part.strip()), "")
        reported = notice_no(line)
        if (not own_notice or not reported or reported == own_notice) and (effective := guideline_date(line)):
            return effective, "본문 시행일자"
    explicit = {
        value for match in re.finditer(
            rf"(?m)^\s*(?:[■□○◈☞※]\s*)?(?:\(?\s*{DATE_LABEL}\s*[:：]?\s*({GUIDE_DATE})"
            rf"|\(?\s*({GUIDE_DATE})\s*\.?\s*{START_WORDS}\s*\)?\s*$"
            rf"|이\s*(?:공고|지침)은\s*({GUIDE_DATE})\s*\.?\s*(?:부터\s*)?시행한다)",
            current_text,
        ) if (value := guideline_date(next(group for group in match.groups() if group)))
    }
    if len(explicit) == 1:
        return explicit.pop(), "본문 단독 시행일자"
    if not explicit and len(announcement_dates) == 1 and own_notice != "2019-429":
        return announcement_dates[0], "관련 공고의 단일 시행일"
    return None, None


def from_attachments(entry, raw_dir):
    if entry.get("effective_dates") or entry["notice_no"] == "2019-429":
        return entry
    formats = {"hwpx": 0, "hwp": 1, "pdf": 2}
    attachments = sorted((value for value in entry.get("attachments", ()) if value.get("format") in formats),
                         key=lambda value: formats[value["format"]])
    for attachment in attachments:
        path = raw_dir / attachment["file"]
        try:
            if sha256(path.read_bytes()) != attachment["sha256"]:
                continue
            text = extract_document(path, attachment["format"])
        except (OSError, ExtractionError):
            continue
        dates = {
            effective for match in re.finditer(
                rf"{DATE_LABEL}\s*[):：]?[^\n]{{0,22}}({GUIDE_DATE})|"
                rf"({GUIDE_DATE})\s*\.?\s*(?:부터\s*)?시행(?:한|한다)",
                text,
            ) if (effective := guideline_date(match[1] or match[2]))
        }
        if dates:
            return {**entry, "effective_dates": sorted(dates), "effective_date_source": attachment["file"]}
    return entry
