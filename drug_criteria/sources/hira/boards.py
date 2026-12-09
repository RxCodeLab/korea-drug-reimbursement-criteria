import hashlib
import json
import re
from functools import partial
from html import unescape
from urllib.parse import parse_qs, urlencode, urlsplit

from drug_criteria.infra.pagination import checked_pages
from drug_criteria.parsing.hira_dates import DATE, first_date, notice_no
from drug_criteria.parsing.hira_drug import Popup
from drug_criteria.sources.hira.cache import decode_cache_text, format_of, missing_attachment


HOST = "https://www.hira.or.kr"


ONC = HOST + "/bbsDummy.do"


ONC_MENU = "HIRAA030023010000"


FAQ_MENU = "HIRAA030023080000"


PORTAL = HOST + "/rc/insu/insuadtcrtr/"


PORTAL_MENU = "HIRAA030069000410"


GUIDE_BOARD = HOST + "/rc/drug/insuadtcrtr/bbsView.do"


ATTACH = re.compile(r"downLoadBbs\(\s*'(\d+)'\s*,\s*'(\d+)'\s*,\s*'(\d+)'\s*,\s*'(\d+)'")


ROWS = re.compile(r"<tr\b[^>]*>(.*?)</tr>", re.I | re.S)


CELLS = re.compile(r'<td\b[^>]*class="([^"]+)"[^>]*>(.*?)</td>', re.I | re.S)


def url(path, **query):
    return path + "?" + urlencode(query)


def plain(html):
    return " ".join(unescape(re.sub(r"<[^>]*>", "", html)).split())


def pagination(html):
    match = re.search(r'class="total-txt".*?</p>', html, re.S)
    counts = re.search(r"([\d,]+)\s*건\s*\[(\d+)/(\d+)페이지\]", plain(match[0])) if match else None
    if not counts:
        raise ValueError("게시판 페이지 수를 확인할 수 없습니다")
    return tuple(int(value.replace(",", "")) for value in counts.groups())


def board_rows(html, *, guideline=False):
    for row in ROWS.findall(html):
        cells = dict(CELLS.findall(row))
        title = cells.get("col-tit", "")
        if guideline:
            link = re.search(r"bbsView\('([^']+)','(\d+)'", title)
            if link:
                address = url(GUIDE_BOARD, pgmid=link[1], brdScnBltNo=4, brdBltNo=link[2], isPopupYn="Y")
                yield {"id": link[2], "title": plain(title), "url": address,
                       "category": plain(cells.get("col-gubun", "")),
                       "posted": first_date(plain(cells.get("col-date", "")))}
        else:
            link = re.search(r'href="([^"]*brdBltNo=(\d+)[^"]*)"', title)
            if link:
                address = url(ONC, pgmid=ONC_MENU, brdScnBltNo=4, brdBltNo=link[2])
                yield {"id": link[2], "title": plain(title), "url": address,
                       "posted": first_date(plain(cells.get("col-date", ""))),
                       "listed_date": first_date(plain(cells.get("col-depart", ""))),
                       "notice_no": notice_no(plain(cells.get("col-num2", "")))}


def faq_rows(html):
    for row in ROWS.findall(html):
        cells = dict(CELLS.findall(row))
        link = re.search(r'href="[^"]*brdBltNo=(\d+)', cells.get("col-tit", ""))
        if link:
            yield {"id": link[1], "number": plain(cells.get("col-num", "")), "category": plain(cells.get("col-num2", "")),
                   "title": plain(cells["col-tit"]), "department": plain(cells.get("col-depart", "")),
                   "posted": first_date(plain(cells.get("col-date", ""))),
                   "url": url(ONC, pgmid=FAQ_MENU, brdScnBltNo=4, brdBltNo=link[1])}


def published_body(html):
    match = re.search(r'<div\s+class="view"(?:\s+[^>]*)?>(.*?)(?=</div>\s*(?:</div>|<dl|<!--)|<DIV id=hwpEditorBoardContent)', html, re.S)
    if match:
        return match[1]
    return ""


def attachments(html):
    for entry in re.findall(r"<li\b[^>]*>(.*?)</li>", html, re.I | re.S):
        match = ATTACH.search(entry)
        if not match:
            continue
        name = plain(entry.split("<a ", 1)[0])
        kind = re.search(r'icon-file-([a-z]+)', entry)
        role = "full" if re.search(r"전\s*문", name) else "amendment"
        address = url(HOST + "/bbs/bbsCDownLoad.do", **dict(zip(
            ("apndNo", "apndBrdBltNo", "apndBrdTyNo", "apndBltNo"), match.groups()
        )))
        yield {"ordinal": match[1], "name": name, "role": role, "hint": kind[1] if kind else "", "url": address}


def popup_attachments(html):
    for ordinal, (source, name) in enumerate(re.findall(
        r"Header\.goDown1\('(/share/intranet/simsabank/paystd/[0-9/]+/RV[0-9]+)',\s*'(.*?)'\)", html
    ), start=1):
        yield {"ordinal": str(ordinal), "name": name,
               "url": url(HOST + "/download.do", src=source, fnm=name)}


def validate_detail(html, row, folder):
    error = f"심평원 상세 구조 또는 게시물 식별 정보 불일치 ({folder}/{row['id']})"
    if not html or not re.search(r"</body>\s*</html>\s*$", html, re.I):
        raise ValueError(error)
    parser = Popup()
    parser.feed(html)
    writer = parser.text("writer")
    posted = first_date(writer if folder in ("onc", "faq") else writer.partition("게시일")[2])
    if (not parser.text("title") or plain(parser.text("title")) != plain(row["title"])
            or not parser.text("view") or not posted or posted != row.get("posted")):
        raise ValueError(error)
    box = re.search(r'<div class="fileBox">(.*?)</div>', html, re.S)
    if folder == "guideline":
        reference = re.search(r"관련근거\s*(.*?)\s*게시일", writer, re.S)
        files = list(popup_attachments(box[1])) if box else []
        if (not reference or "".join(reference[1].split()) != "".join(row["reference"].split())
                or (box is None and "goDown1(" in html)
                or (box is not None and (not files or box[1].count("goDown1(") != len(files)))):
            raise ValueError(error)
        return
    canonical = re.search(r"\bfurl\s*:\s*'([^']+)'", html)
    query = parse_qs(urlsplit(unescape(canonical[1])).query) if canonical else {}
    files = list(attachments(box[1])) if box else []
    if (query.get("brdBltNo") != [row["id"]]
            or "downLoadBbs(" in (html if box is None else html[:box.start()] + html[box.end():])
            or (box is not None and box[1].count("downLoadBbs(") != len(files))
            or len({file["ordinal"] for file in files}) != len(files)
            or any(parse_qs(urlsplit(file["url"]).query)["apndBrdBltNo"] != [row["id"]] for file in files)):
        raise ValueError(error)


def detail_attachments(html, folder):
    return popup_attachments(html) if folder == "guideline" else attachments(html)


def notice_detail_hash(html, folder):
    parser = Popup()
    parser.feed(html)
    detail = [parser.text("title"), parser.text("view"), list(detail_attachments(html, folder))]
    return hashlib.sha256(json.dumps(detail, ensure_ascii=False).encode()).hexdigest()


def enrich(cache, row, folder, *, min_attachments=0):
    path = f"{folder}/{row['id']}.html"
    options = {}
    if cache.publication:
        def validate(html):
            validate_detail(html, row, folder)
            if min_attachments and len(list(detail_attachments(html, folder))) < min_attachments:
                raise ValueError(f"기존 심평원 상세 첨부가 누락되었습니다 ({folder}/{row['id']})")

        options = {"refresh": cache.refresh_notice(row), "validate": validate,
                   "notice_id": f"{folder}/{row['id']}"}
    html = cache.html(row["url"], path, revision=row, **options)
    entry = {**row, "html": path}
    if cache.publication:
        entry["detail_sha256"] = notice_detail_hash(html, folder)
    if folder == "guideline":
        if cache.publication:
            entry["attachments"] = [{**item, "role": "amendment"} for item in popup_attachments(html)]
        return entry
    body = plain(published_body(html))
    effective = re.findall(rf"({DATE})\s*\.?\s*(?:부터\s*)?시행", body)
    valid_from = sorted({first_date(match[0]) for match in effective if first_date(match[0])})
    if not valid_from:
        full_dates = sorted({match[1] for match in re.finditer(r"공고전문[_ ]+(20\d{6})", html)})
        valid_from = full_dates
    return {**entry, "attachments": list(attachments(html)),
            "effective_dates": valid_from, "notice_no": row.get("notice_no") or notice_no(body)}


def blocked(error):
    return getattr(error, "status", None) == 429 or getattr(error.__cause__, "code", None) in (401, 403, 429)


def save_attachment(cache, folder, row, attachment, detail_hash=None):
    path = f"{folder}/attachments/{row['id']}-{attachment['ordinal']}.bin"
    try:
        body = cache.get(attachment["url"], path, missing_ok=folder == "guideline_amendment",
                         attachment_date=row.get("posted") or "", revision={"row": row, "attachment": attachment, "detail_sha256": detail_hash})
    except RuntimeError as exc:
        if blocked(exc):
            raise
        return {**attachment, "error": str(exc)}
    fmt = format_of(body)
    file = {**attachment, "file": path, "format": fmt,
            "sha256": hashlib.sha256(body).hexdigest(), "bytes": len(body)}
    if fmt:
        return file
    if folder == "guideline_amendment" and missing_attachment(decode_cache_text(body)):
        return {**file, "missing": True}
    return {**file, "error": "첨부 응답의 파일 형식 확인 실패"}


def checked_board(cache, folder, address, *, guideline=False, required_ids=(), rows_of=None):
    def fetch(page, retry):
        html = cache.html(address(page), f"{folder}/list-{page:02}.html", refresh=True, force=retry)
        total, returned, last = pagination(html)
        if not total:
            raise ValueError(f"심평원 게시판이 비어 있습니다 ({folder})")
        rows = [(entry["id"], entry) for entry in (rows_of or partial(board_rows, guideline=guideline))(html)]
        return total, returned, last, rows

    return checked_pages(fetch, 30, f"심평원 게시판 ({folder})", required_ids=required_ids)
