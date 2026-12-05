import hashlib
import re
from html import unescape

from drug_criteria.infra.checked_files import write_bytes, write_checked_json
from drug_criteria.infra.common import validate_credential_urls
from drug_criteria.parsing.documents import ExtractionError, RhwpVersionError, extract_document
from drug_criteria.parsing.hira_drug import Popup
from drug_criteria.sources.hira.boards import HOST, attachments, url
from drug_criteria.sources.hira.cache import Cache, format_of
from drug_criteria.sources.law.drug import safe_filename


def kogl_types(body):
    return sorted({int(value) for value in re.findall(
        r"공공누리(?:\s*\(\s*KOGL\s*\))?\s*제\s*([1-4])\s*유형", body, re.I
    )})


def post_kogl_types(html):
    view = re.search(r'<div\s+class="view"(?:\s[^>]*)?>(.*?)(?=<form name="pageFrm"|</article>|</body>)',
                     html, re.S | re.I)
    if not view:
        return []
    block = re.sub(r"<!--.*?-->|<(script|style)\b[^>]*>.*?</\1>", "", view[1], flags=re.S | re.I)
    labels = re.findall(r'<img\b[^>]*\balt="([^"]+)"', block, re.I)
    return kogl_types(unescape(re.sub(r"<[^>]+>", " ", block) + " ".join(labels)))


def popup_attachments(html):
    for ordinal, (source, name) in enumerate(re.findall(
        r"Header\.goDown1\('(/share/intranet/simsabank/paystd/[0-9/]+/RV[0-9]+)','([^']+)'\)", html
    ), start=1):
        yield {"ordinal": str(ordinal), "name": name,
               "url": url(HOST + "/download.do", src=source, fnm=name)}


def collect(address, output):
    folder = hashlib.sha256(address.encode()).hexdigest()
    cache = Cache(output)
    path = f"{folder}/post.html"
    manifest = output / folder / "manifest.json"
    manifest.unlink(missing_ok=True)
    html = cache.html(address, path)
    parser = Popup()
    parser.feed(html)
    title, body = parser.text("title"), parser.text("view")
    if not body:
        raise ValueError("심평원 게시물 본문을 확인할 수 없습니다")
    body_path = output / folder / "body.txt"
    write_bytes(body_path, validate_credential_urls(body, replacement="[인증 주소 제외]").encode())
    records = []
    seen = set()
    popup_files = list(popup_attachments(html))
    if len(popup_files) != len(parser.fields["files"]):
        raise ValueError("심평원 팝업 첨부 다운로드 주소를 확인할 수 없습니다")
    for item in (*attachments(html), *popup_files):
        if item["url"] in seen:
            continue
        seen.add(item["url"])
        payload = cache.get(item["url"], f"{folder}/attachment-{len(seen)}.bin")
        fmt = format_of(payload)
        if fmt not in {"hwp", "hwpx", "pdf"}:
            raise ValueError("심평원 첨부 응답의 문서 형식을 확인할 수 없습니다")
        target = output / folder / (safe_filename(item["name"], len(seen)) + f".{fmt}")
        write_bytes(target, payload)
        try:
            text = extract_document(target, fmt, annex=False)
        except RhwpVersionError:
            raise
        except ExtractionError:
            text = ""
        records.append({**item, "file": target.name, "format": fmt, "size": len(payload),
                        "sha256": hashlib.sha256(payload).hexdigest(), "kogl_types": kogl_types(text)})
    result = {"source_page": address, "title": title, "page_sha256": hashlib.sha256(
        (output / path).read_bytes()).hexdigest(), "body_kogl_types": sorted(set(kogl_types(body) + post_kogl_types(html))),
        "attachments": records}
    write_checked_json(manifest, result)
    return result
