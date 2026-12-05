import hashlib
import re
from collections import defaultdict
from datetime import datetime
from html import unescape
from html.parser import HTMLParser
from urllib.parse import urlencode

from drug_criteria.contracts.text_normalization import normalize_punctuation


ROOT = "https://www.hira.or.kr/rc/insu/insuadtcrtr/"
POPUP_ID = re.compile(r"[0-9]{8}/[0-9]+/[0-9]+")
CLASS_PREFIX = re.compile(r"^\[\s*(일반\s*원칙|[0-9]{3})\s*\]\s*")
HANDBOOK_CITATION = re.compile(r"고시\s*제\s*(\d{4}-\d+)호\s*(\d{2})\.\s*(\d{1,2})\.\s*(\d{1,2})")
LIST_NOTICE = re.compile(r"(?<!\d)(\d{4}-\d+)")
DATE = re.compile(r"(\d{4})\s*[.\-년/]\s*(\d{1,2})\s*[.\-월/]\s*(\d{1,2})")
POPUP_CALL = re.compile(r"viewInsuAdtCrtr\(\d+,\s*'(\d{8})',\s*'(\d+)',\s*'(\d+)',\s*'(\d+)'\)")


def popup_url(popup_id):
    if not POPUP_ID.fullmatch(popup_id):
        raise ValueError("HIRA 팝업 식별자가 잘못되었습니다")
    params = dict(zip(("mtgHmeDd", "mtgMtrRegSno", "sno"), popup_id.split("/")))
    return ROOT + "InsuAdtCrtrPopup.do?" + urlencode(params)


def title_head(title):
    return CLASS_PREFIX.sub("", normalize_punctuation(title))


def date_ok(value):
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]{8}", value):
        return False
    try:
        datetime.strptime(value, "%Y%m%d")
    except ValueError:
        return False
    return True


def plain(html):
    return unescape(re.sub(r"<[^>]+>", "", html)).strip()


def parse_list(payload):
    html = payload.decode("utf-8")
    paging = re.search(r'class="fcO">([\d,]+)</span>건 \[(\d+)/(\d+)페이지\]', html)
    if not paging:
        raise ValueError("목록 페이지 정보를 읽을 수 없습니다")
    total, page, pages = (int(value.replace(",", "")) for value in paging.groups())
    rows = []
    for tr in re.findall(r"<tr\b[^>]*>(.*?)</tr>", html, re.S):
        call = POPUP_CALL.search(tr)
        if not call:
            continue
        published, sno, registration, row_no = call.groups()
        title = re.search(r'class="col-tit">\s*<a\b[^>]*>(.*?)</a>', tr, re.S)
        source = re.search(r'class="col-num2">(.*?)</td>', tr, re.S)
        ids = {"mtgHmeDd": published, "mtgMtrRegSno": registration, "sno": sno}
        rows.append({
            "id": f"{published}/{registration}/{sno}", **ids, "row": int(row_no),
            "list_title": plain(title[1]), "basis": plain(source[1]),
            "url": ROOT + "InsuAdtCrtrPopup.do?" + urlencode(ids),
        })
    return total, page, pages, rows


class Popup(HTMLParser):
    BLOCKS = {"br", "div", "p", "li", "tr", "td", "th", "ul", "h1", "h2", "h3", "table"}
    VOID = {"br", "hr", "img", "input", "link", "meta", "col", "wbr"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.stack = []
        self.fields = defaultdict(list)

    def handle_starttag(self, tag, attrs):
        classes = set(dict(attrs).get("class", "").split())
        field = self.stack[-1][1] if self.stack else None
        if tag == "div":
            field = next((name for name in ("title", "view", "fileBox") if name in classes), field)
        elif tag == "ul" and "writer" in classes:
            field = "writer"
        if field and tag in self.BLOCKS:
            self.fields[field].append("\n")
        if tag not in self.VOID:
            self.stack.append((tag, field))
        if tag == "a" and field == "fileBox":
            action = dict(attrs).get("onclick", "")
            filename = re.search(r"goDown1\('[^']*','([^']*)'\)", action)
            if filename:
                self.fields["files"].append(filename[1])

    def handle_endtag(self, tag):
        for index in range(len(self.stack) - 1, -1, -1):
            if self.stack[index][0] == tag:
                _, field = self.stack[index]
                if field and tag in self.BLOCKS:
                    self.fields[field].append("\n")
                del self.stack[index:]
                break

    def handle_data(self, data):
        if self.stack and self.stack[-1][1] and self.stack[-1][0] not in {"script", "style"}:
            self.fields[self.stack[-1][1]].append(data)

    def text(self, field):
        return normalize_punctuation("".join(self.fields[field])).strip()


def popup_notice(payload):
    parser = Popup()
    parser.feed(payload.decode("utf-8"))
    lines = parser.text("writer").splitlines()
    classification = [line.removeprefix("분류").strip() for line in lines if line.startswith("분류")]
    basis = [line.removeprefix("관련근거").strip() for line in lines if line.startswith("관련근거")]
    if classification == ["고시"] and len(basis) == 1:
        match = re.fullmatch(r"(?:(고시)\s*)?제\s*([0-9]{4}-[0-9]+)\s*(호)?\s*\(\s*약제\s*\)", basis[0])
        if match and (match[1] or match[3]):
            return match[2]
    return None


SECTION = re.compile(
    r"(?m)^[^\S\n]*[■□◆][^\S\n]*(?P<heading>"
    r"(?:고시\s*)?(?:신설\s*/\s*개정|신설|개정|변경|삭제)\s*"
    r"(?:전체\s*내용|고시\s*번호[^\n]*|사유[^\n]*)|"
    r"관련\s*(?:근거|문헌)[^\n]*|변경\s*(?:전|후)\s*고시\s*번호[^\n]*|"
    r"고시\s*변경\s*이력[^\n]*)[^\S\n]*$"
)
LEGACY_DATE = re.compile(
    r"(?m)^\s*(?:[*※■(]\s*)?(?:고시\s*)?시행일\s*[:：]\s*(" + DATE.pattern + r")"
)
LEGACY_METADATA = re.compile(
    r"(?m)^[^\S\n]*[*※■(][^\S\n]*(?:(?:고시\s*)?시행일|종전\s*고시|"
    r"(?:신설|변경|개정|삭제)\s*사유|관련\s*(?:근거|문헌))\s*[:：]"
)
SUPERSEDED = re.compile(
    r"(?m)^\s*[※→]?\s*(?:동|해당|본)\s*(?:고시|기준)(?:는|은)\s*"
    r"[^\n]{0,110}?" + LIST_NOTICE.pattern + r"[^\n]{0,70}?(삭제|폐지|변경|개정)되"
)


def references(text):
    entries = []
    for line in text.splitlines():
        number = LIST_NOTICE.search(line)
        match = DATE.search(line)
        if number:
            try:
                date = datetime(*map(int, match.groups())).strftime("%Y%m%d") if match else None
            except ValueError:
                date = None
            entries.append({"notice_no": number[1], "effective": date})
    return entries


def title_parts(title):
    title = normalize_punctuation(title)
    prefix = CLASS_PREFIX.match(title)
    if prefix:
        return re.sub(r"\s", "", prefix[1]), title[prefix.end():].strip()
    return None, title


def parse_popup(payload, row):
    parser = Popup()
    parser.feed(payload.decode("utf-8"))
    title = parser.text("title")
    view = parser.text("view").replace("\r\n", "\n").replace("\r", "\n")
    if not title or not view:
        raise ValueError("팝업 제목 또는 본문이 없습니다")
    published_raw = re.search(r"게시일\s*(" + DATE.pattern + r")", parser.text("writer"))
    if not published_raw:
        raise ValueError("팝업 게시 정보가 없습니다")
    published = datetime(*map(int, published_raw.groups()[1:])).strftime("%Y%m%d")
    listed_class, _ = title_parts(row["list_title"])
    title_class, head = title_parts(title)
    obsolete = SUPERSEDED.search(view)
    superseded = None
    if obsolete:
        superseded = {**references(obsolete[0])[0], "action": obsolete[2]}
    sections = list(SECTION.finditer(view))
    text = view[:sections[0].start()].strip() if sections else view
    current = []
    history = []
    for index, section in enumerate(sections):
        start = section.end()
        end = sections[index + 1].start() if index + 1 < len(sections) else len(view)
        body = view[start:end].strip()
        heading = re.sub(r"\s+", "", section["heading"])
        if heading.endswith("전체내용"):
            text = body
        elif heading.startswith(("변경전고시번호", "고시변경이력")):
            history.extend(references(body))
        elif "고시번호" in heading:
            current.extend(references(body))
    basis = LIST_NOTICE.search(row["basis"])
    if basis and not any(entry["notice_no"] == basis[1] and entry["effective"] for entry in current):
        for date in LEGACY_DATE.finditer(view):
            current.extend(references(f"{basis[1]} {date[1]}"))
    for older in re.finditer(r"(?m)^\s*[*※■]\s*종전\s*고시\s*[:：]\s*([^\n]+)", view):
        history.extend(references(older[1]))
    legacy_metadata = LEGACY_METADATA.search(text)
    if legacy_metadata:
        text = text[:legacy_metadata.start()].strip()
    class_no = title_class or listed_class
    if not class_no:
        for filename in parser.fields["files"]:
            prefix = re.match(r"^고시\s*제?\s*\d{4}-\d+\s*호?\s*", filename)
            if prefix:
                class_no, _ = title_parts(filename[prefix.end():])
            if class_no:
                break
    return {"title": title, "head": head, "class_no": class_no, "published": published,
            "superseded": superseded,
            "text": text, "history": history, "current_references": current,
            "html_sha256": hashlib.sha256(payload).hexdigest()}


def list_drugs(rows):
    return [row for row in rows if re.search(r"\(\s*약제\s*\)", row["basis"])]


def popup_dates(popup, notice):
    return {ref["effective"] for ref in popup["current_references"]
            if ref["notice_no"] == notice and ref["effective"]}
