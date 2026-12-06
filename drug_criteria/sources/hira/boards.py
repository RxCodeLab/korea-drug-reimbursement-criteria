import hashlib
import re
from html import unescape
from urllib.parse import urlencode

from drug_criteria.parsing.hira_dates import DATE, first_date, notice_no
from drug_criteria.sources.hira.cache import format_of


HOST = "https://www.hira.or.kr"


ONC = HOST + "/bbsDummy.do"


ONC_MENU = "HIRAA030023010000"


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


def enrich(cache, row, folder):
    path = f"{folder}/{row['id']}.html"
    html = cache.html(row["url"], path, revision=row)
    body = plain(published_body(html))
    effective = re.findall(rf"({DATE})\s*\.?\s*(?:부터\s*)?시행", body)
    valid_from = sorted({first_date(match[0]) for match in effective if first_date(match[0])})
    if not valid_from:
        full_dates = sorted({match[1] for match in re.finditer(r"공고전문[_ ]+(20\d{6})", html)})
        valid_from = full_dates
    return {**row, "html": path, "attachments": list(attachments(html)),
            "effective_dates": valid_from, "notice_no": row.get("notice_no") or notice_no(body)}


def blocked(error):
    return re.search(r"HTTP Error (401|403|429)\b", str(error)) is not None


def save_attachment(cache, folder, row, attachment):
    path = f"{folder}/attachments/{row['id']}-{attachment['ordinal']}.bin"
    try:
        body = cache.get(attachment["url"], path, revision={"row": row, "attachment": attachment})
    except RuntimeError as exc:
        if blocked(exc):
            raise
        return {**attachment, "error": str(exc)}
    fmt = format_of(body)
    return {**attachment, "file": path, "format": fmt,
            "sha256": hashlib.sha256(body).hexdigest(), "bytes": len(body),
            **({"error": "첨부 응답의 파일 형식 확인 실패"} if not fmt else {})}


def checked_board(cache, folder, address, *, guideline=False):
    rows = {}
    page = 1
    while True:
        html = cache.html(address(page), f"{folder}/list-{page:02}.html", refresh=True)
        total, returned, last = pagination(html)
        if page != returned:
            raise ValueError(f"게시판 페이지 불일치 ({page}, {returned})")
        for entry in board_rows(html, guideline=guideline):
            rows.setdefault(entry["id"], entry)
        if page >= last:
            return total, list(rows.values())
        page += 1
