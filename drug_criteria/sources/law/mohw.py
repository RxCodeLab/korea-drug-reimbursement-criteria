import hashlib
import re
import unicodedata
from html import unescape
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import parse_qs, urlencode, urlsplit

from drug_criteria.infra.attachment_urls import validate_attachment_urls
from drug_criteria.infra.checked_files import write_bytes, write_checked_json
from drug_criteria.infra.common import (
    LAW_ATTACHMENT_FORMAT_RANK, RULE_NAME, attachment_role, http_get, validate_credential_urls,
)
from drug_criteria.parsing.documents import ExtractionError, RhwpVersionError, extract_document
from drug_criteria.parsing.hira_dates import dates, notice_no
from drug_criteria.sources.law.drug import download_attachment, format_for_name, validate_payload
from drug_criteria.sources.law.renditions import _attachment_path

HOST = "https://www.mohw.go.kr"
BOARD = {"mid": "a10409020000", "bid": "0026"}
REVIEWED_POSTS = {"2025-224": "1488365"}
DATE = r"(?:(?:19|20)?\d{2})\s*[.년/\-]\s*\d{1,2}\s*[.월/\-]\s*\d{1,2}\s*[.일]?"


def board_url(**query):
    return HOST + "/board.es?" + urlencode({**BOARD, **query})


def plain(markup):
    return " ".join(unescape(re.sub(r"<[^>]+>", " ", markup)).split())


def page_matches(html, number):
    for row in re.findall(r"<tr\b[^>]*>(.*?)</tr>", html, re.S):
        field = re.search(r'<td[^>]+data-label="발령번호"[^>]*>(.*?)</td>', row, re.S)
        if not field or notice_no(plain(field[1])) != number:
            continue
        link = re.search(r'href="(/board\.es\?[^"]+)"', row)
        if not link:
            raise ValueError("복지부 목록의 게시물 링크가 없습니다")
        query = parse_qs(urlsplit(unescape(link[1])).query)
        post = query.get("list_no", [""])[0]
        if not post.isdecimal() or query.get("bid") != ["0026"]:
            raise ValueError("복지부 목록의 게시물 식별자가 잘못되었습니다")
        yield post


def search_posts(number, get):
    posts = set()
    year, serial = number.split("-")
    terms = (f"제{number}호", number, f"{year}-{int(serial):03d}", f"{year} - {serial}")
    for term in dict.fromkeys(terms):
        page = 1
        while True:
            payload = get(board_url(act="list", keyField="DATA01", keyWord=term, nPage=page))
            html = payload.decode("utf-8")
            pages = re.search(r'class="current">\s*페이지\s*<strong>(\d+)</strong>\s*/\s*<b>(\d+)</b>', html)
            empty = re.search(r'전체\s*<b>0건</b>', html)
            if not pages or int(pages[1]) != page:
                raise ValueError("복지부 목록 페이지를 확인할 수 없습니다")
            last = int(pages[2])
            if last > 20:
                raise ValueError("복지부 발령번호 검색이 적용되지 않았습니다")
            posts.update(page_matches(html, number))
            if page >= last or empty:
                break
            page += 1
        if posts:
            return sorted(posts)
    return []


def effective_dates(body, issued):
    matches = re.findall(
        rf"시행일\s*[:：]?\s*({DATE})|({DATE})\s*(?:진료분\s*)?(?:부터\s*)?"
        r"(?:(?:소급\s*)?적용[·ㆍ]\s*)?시행",
        body,
    )
    effective = set()
    for left, right in matches:
        value = left or right
        if re.match(r"\d{2}\s*[.년/\-]", value):
            value = "20" + value
        effective.update(dates(value))
    if re.search(r"(?:발령|공포)한\s*날(?:부터)?\s*시행|시행일\s*[:：]?\s*발령일(?:로부터|부터)", body):
        effective.update(issued)
    for month, day in re.findall(r"이\s*고시는\s*(\d{1,2})월\s*(\d{1,2})일\s*부터\s*시행", body):
        for signed in issued:
            effective.update(dates(f"{signed[:4]}년 {month}월 {day}일"))
    return effective


def detail_dates(html):
    content = re.search(r'<div class="contents">(.*?)(?=<div class="file">|<div class="board_)', html, re.S)
    if not content:
        raise ValueError("복지부 고시 게시물의 본문을 확인할 수 없습니다")
    issued = re.search(r"<strong>제[.·]개정일</strong>\s*<span>([^<]+)", html)
    issued_dates = dates(issued[1]) if issued else []
    body = plain(content[1])
    if not issued_dates:
        signed = re.search(rf"({DATE})\s*보건복지부\s*장관", body)
        issued_dates = dates(signed[1]) if signed else []
    return issued_dates, effective_dates(body, issued_dates)


def _notice_texts(html, post, get, name):
    rule_title = re.sub(r"[^가-힣]", "", name.removesuffix("(약제)"))
    candidates = []
    for ordinal, (address, name) in board_files(html, post).items():
        fmt = format_for_name(name)
        role = attachment_role(name)
        if fmt in LAW_ATTACHMENT_FORMAT_RANK and (
            role == "notice" or (role == "other" and rule_title in re.sub(r"[^가-힣]", "", name))
        ):
            candidates.append((LAW_ATTACHMENT_FORMAT_RANK[fmt], ordinal, address, fmt))
    with TemporaryDirectory() as staged:
        for _, _, address, fmt in sorted(candidates):
            path = Path(staged) / f"notice.{fmt}"
            payload = get(address)
            validate_attachment_urls(payload)
            path.write_bytes(payload)
            validate_payload(path, fmt)
            try:
                text = extract_document(path, fmt, annex=False)
            except RhwpVersionError:
                raise
            except ExtractionError:
                continue
            if text.strip():
                yield text


def _notice_matches(version, html, post, get, law, *, require_document=False):
    issued, effective = detail_dates(html)
    expected_issue = version["발령일자"]
    expected_effective = version["시행일자"]
    if not require_document and expected_issue in issued and expected_effective in effective:
        return True
    law_hashes = None
    for text in _notice_texts(html, post, get, version.get("행정규칙명", RULE_NAME)):
        header = re.match(r"\s*보\s*건\s*복\s*지\s*부\s*고\s*시\s*([^\n]+)", text)
        if not header or notice_no(header[1]) != version["발령번호"]:
            continue
        body = " ".join(text.split())
        signed = re.search(rf"({DATE})\s*보\s*건\s*복\s*지\s*부\s*장\s*관", body)
        signed_dates = dates(signed[1]) if signed else []
        if expected_effective not in effective_dates(body, signed_dates):
            continue
        if expected_issue in signed_dates:
            return True
        if law:
            if law_hashes is None:
                folder, meta = law
                law_hashes = {
                    body_hash(_attachment_path(folder, item), item["format"])
                    for item in meta["attachments"] if item["role"] == "notice"
                }
            if _text_hash(text) in law_hashes:
                return True
    return False


def find_notice(version, get=http_get, *, law=None):
    number = version["발령번호"]
    matched = []
    reviewed_post = REVIEWED_POSTS.get(number)
    posts = set(search_posts(number, get))
    if reviewed_post:
        posts.add(reviewed_post)
    for post in sorted(posts):
        address = board_url(list_no=post, act="view")
        payload = get(address)
        html = payload.decode("utf-8")
        field = re.search(r"<strong>발령번호</strong>\s*<span>([^<]+)", html)
        mislabeled = not field or notice_no(field[1]) != number
        if mislabeled and post != reviewed_post:
            raise ValueError("복지부 목록과 상세의 발령번호가 다릅니다")
        if _notice_matches(version, html, post, get, law, require_document=post == reviewed_post):
            matched.append((post, address, payload))
    if len(matched) != 1:
        raise ValueError(f"복지부 고시 번호·시행일 및 발령 근거 일치 게시물이 {len(matched)}건입니다: {number}")
    return matched[0]


def board_files(html, post):
    links = {}
    for href, name in re.findall(r'href="(/boardDownload\.es\?[^"]+)"\s+title="([^"]+)"', html):
        parts = urlsplit(unescape(href))
        query = parse_qs(parts.query, keep_blank_values=True)
        seq = query.get("seq", [""])[0]
        if (query != {"bid": ["0026"], "list_no": [post], "seq": [seq]}
                or not seq.isdecimal() or int(seq) < 1 or parts.fragment):
            raise ValueError("복지부 첨부 식별자가 게시물과 일치하지 않습니다")
        ordinal = int(seq)
        candidate = HOST + unescape(href), unescape(name)
        if links.setdefault(ordinal, candidate) != candidate:
            raise ValueError("복지부 첨부 순번이 중복되었습니다")
    if not links:
        raise ValueError("복지부 게시물에서 첨부 목록을 확인할 수 없습니다")
    return links


def body_hash(path, fmt):
    try:
        body = extract_document(path, fmt, annex=False)
    except RhwpVersionError:
        raise
    except ExtractionError:
        return None
    return _text_hash(body)


def _text_hash(body):
    validate_credential_urls(body)
    normalized = "".join(unicodedata.normalize("NFKC", body).split())
    return hashlib.sha256(normalized.encode()).hexdigest() if normalized else None


def _review_version(html, post):
    title = re.search(r'<article class="board_view">\s*<h2 class="title">(.*?)</h2>', html, re.S)
    if not title or not plain(title[1]):
        raise ValueError("복지부 게시물 제목을 확인할 수 없습니다")
    field = re.search(r"<strong>발령번호</strong>\s*<span>([^<]+)", html)
    issued, effective = detail_dates(html)
    return {
        "행정규칙일련번호": f"mohw-{post}",
        "행정규칙명": plain(title[1]),
        "발령번호": (notice_no(field[1]) or "") if field else "",
        "발령일자": issued[0] if len(issued) == 1 else "",
        "시행일자": next(iter(effective)) if len(effective) == 1 else "",
    }


def collect(version, output, *, law=None, post=None, get=http_get, download=download_attachment):
    if post is None:
        post, address, payload = find_notice(version, get, law=law)
        html = payload.decode("utf-8")
    else:
        if not re.fullmatch(r"[0-9]+", post):
            raise ValueError("복지부 게시물 ID는 숫자로 지정해야 합니다")
        address = board_url(list_no=post, act="view")
        payload = get(address)
        html = payload.decode("utf-8")
        if version is None:
            version = _review_version(html, post)
        else:
            field = re.search(r"<strong>발령번호</strong>\s*<span>([^<]+)", html)
            if not field or notice_no(field[1]) != version["발령번호"] or not _notice_matches(version, html, post, get, law):
                raise ValueError("독립 질의응답 게시물의 발령번호 또는 날짜가 검토 기록과 다릅니다")
    folder = output / post
    folder.mkdir(parents=True, exist_ok=True)
    files = board_files(html, post)
    (folder / "manifest.json").unlink(missing_ok=True)
    write_bytes(folder / "post.html", validate_credential_urls(html, replacement="[인증 주소 제외]").encode())
    originals = law[1]["attachments"] if law else []
    law_text = {}
    records = []
    for seq, (link, name) in sorted(files.items()):
        if format_for_name(name) not in LAW_ATTACHMENT_FORMAT_RANK:
            records.append({"ordinal": seq, "source_url": link, "original_name": name, "status": "unsupported"})
            continue
        with TemporaryDirectory(dir=folder) as stage:
            record, temporary = download(Path(stage), seq, link, name)
            staged = temporary.replace(Path(stage) / record["stored_name"])
            validate_attachment_urls(staged.read_bytes())
            text = body_hash(staged, record["format"])
            duplicates = [item["ordinal"] for item in originals if item["sha256"] == record["sha256"]]
            if not duplicates and text:
                for item in originals:
                    ordinal = item["ordinal"]
                    if ordinal not in law_text:
                        law_text[ordinal] = body_hash(_attachment_path(law[0], item), item["format"])
                    if law_text[ordinal] == text:
                        duplicates.append(ordinal)
            staged.replace(folder / record["stored_name"])
        board_duplicates = [item["ordinal"] for item in records
                            if item.get("sha256") == record["sha256"] or (text and item.get("body_sha256") == text)]
        records.append({**record, "body_sha256": text, "law_duplicate_ordinals": duplicates,
                        "board_duplicate_ordinals": board_duplicates})
    result = {"version": version, "post_id": post, "source_page": address,
              "page_sha256": hashlib.sha256(payload).hexdigest(), "attachments": records}
    write_checked_json(folder / "manifest.json", result)
    return result
