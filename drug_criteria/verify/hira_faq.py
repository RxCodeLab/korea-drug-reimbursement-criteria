import json
import sys
from hashlib import sha256

from drug_criteria.infra.common import validate_credential_fields
from drug_criteria.parsing.documents import ExtractionError, RhwpVersionError, extract_document
from drug_criteria.sources.hira.boards import notice_detail_hash, plain, published_body, validate_detail
from drug_criteria.sources.hira.cache import decode_cache_text
from drug_criteria.verify.series import raw_hira_file

FAQ_FIELDS = ("id", "number", "category", "title", "department", "posted", "url")
TEXT_ORDER = ("hwpx", "hwp", "pdf")


def warn(message):
    print(f"경고: {message}", file=sys.stderr, flush=True)


def text_files(files):
    readable = [item for item in files if item.get("file") and item.get("format") in TEXT_ORDER and not item.get("error")]
    if any(item["format"] != "pdf" for item in readable):
        readable = [item for item in readable if item["format"] != "pdf"]
    best = {}
    for item in readable:
        kept = best.get(item["name"])
        if kept is None or TEXT_ORDER.index(item["format"]) < TEXT_ORDER.index(kept["format"]):
            best[item["name"]] = item
    return sorted(best.values(), key=lambda item: int(item["ordinal"]))


def attachment_text(root, row, extract):
    texts = []
    for item in text_files(row.get("attachments", [])):
        try:
            path = raw_hira_file(root, item["file"])
            if sha256(path.read_bytes()).hexdigest() != item["sha256"]:
                raise ValueError("해시 불일치")
            texts.append(str(extract(path, item["format"], annex=False)))
        except (OSError, ValueError, ExtractionError, RhwpVersionError) as error:
            warn(f"심평원 항암제 FAQ 첨부를 연결에 쓰지 못했습니다 (faq/{row['id']}-{item['ordinal']}: {error})")
    return texts


def faq_posts(data, *, extract=extract_document):
    root = data / "raw_hira"
    try:
        listing = json.loads((root / "listings.json").read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    if "faq" not in listing:
        return None
    try:
        listed = validate_credential_fields(listing["faq"])
        rows = validate_credential_fields(json.loads((root / "faq.json").read_text(encoding="utf-8")))
        if sorted((row["id"], row["url"]) for row in rows) != sorted((row["id"], row["url"]) for row in listed):
            raise ValueError("목록과 상세 수집 자료가 다릅니다")
    except (OSError, ValueError, KeyError, TypeError) as error:
        warn(f"심평원 항암제 FAQ 수집 자료를 읽지 못해 FAQ 링크 없이 만듭니다 ({error})")
        return None
    by_id = {row["id"]: row for row in listed}
    posts = []
    for row in rows:
        try:
            if row.get("error") or any(row.get(field) != by_id[row["id"]].get(field) for field in FAQ_FIELDS):
                raise ValueError("상세 수집 실패")
            detail = raw_hira_file(root, row["html"])
            charset_path = detail.with_suffix(detail.suffix + ".charset.json")
            charset = json.loads(charset_path.read_text(encoding="utf-8")) if charset_path.is_file() else None
            html = decode_cache_text(detail.read_bytes(), charset)
            validate_detail(html, row, "faq")
            if notice_detail_hash(html, "faq") != row["detail_sha256"]:
                raise ValueError("상세 내용이 수집 목록과 일치하지 않습니다")
        except (OSError, ValueError, KeyError) as error:
            warn(f"심평원 항암제 FAQ 게시물을 뺍니다 (faq/{row.get('id')}: {error})")
            continue
        body = "\n".join([plain(published_body(html)), *attachment_text(root, row, extract)])
        posts.append({**{field: row[field] for field in FAQ_FIELDS}, "body": body})
    return posts
