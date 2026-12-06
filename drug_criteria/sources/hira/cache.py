import codecs
import hashlib
import json
import re
import time
from collections import defaultdict
from urllib.parse import urlsplit
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from drug_criteria.contracts.criteria_constants import norm_title
from drug_criteria.contracts.research_paths import HIRA_RAW
from drug_criteria.contracts.text_normalization import normalize_punctuation
from drug_criteria.infra.attachment_urls import OLE_SIGNATURE, validate_attachment_urls
from drug_criteria.infra.checked_files import safe_url, write_bytes, write_checked_json
from drug_criteria.infra.common import HTTP_TIMEOUT_SECONDS, UA, validate_credential_urls
from drug_criteria.parsing.hira_drug import (
    HANDBOOK_CITATION,
    LIST_NOTICE,
    date_ok,
    list_drugs,
    parse_list,
    parse_popup,
    popup_dates,
)


PORTAL = "hira_portal"
PUBLISHERS = {"HIRA", "건강보험심사평가원"}
CLASS_REFERENCE_2024 = (
    "https://repository.hira.or.kr/bitstream/2019.oak/3428/2/"
    "%EC%9A%94%EC%96%91%EA%B8%89%EC%97%AC%EC%9D%98%20%EC%A0%81%EC%9A%A9%EA%B8%B0%EC%A4%80"
    "%20%EB%B0%8F%20%EB%B0%A9%EB%B2%95%EC%97%90%20%EA%B4%80%ED%95%9C%20%EC%84%B8%EB%B6%80"
    "%EC%82%AC%ED%95%AD%28%EC%95%BD%EC%A0%9C%29%282024%EB%85%847%EC%9B%94%29.pdf"
)
CLASS_REFERENCE_2017 = (
    "https://repository.hira.or.kr/bitstream/2019.oak/1277/2/"
    "%EC%9A%94%EC%96%91%EA%B8%89%EC%97%AC%EC%9D%98%20%EC%A0%81%EC%9A%A9%EA%B8%B0%EC%A4%80"
    "%20%EB%B0%8F%20%EB%B0%A9%EB%B2%95%EC%97%90%20%EA%B4%80%ED%95%9C%20%EC%84%B8%EB%B6%80"
    "%EC%82%AC%ED%95%AD%28%EC%95%BD%EC%A0%9C%29%EA%B3%BC%20%EC%8B%AC%EC%82%AC%EC%A7%80"
    "%EC%B9%A8%282017%EB%85%84%207%EC%9B%94%ED%8C%90%29.pdf"
)


def popup_path(raw, popup_id):
    return raw / f"popup-{popup_id.replace('/', '-')}.html"


def cached_list_rows(raw):
    return {item["id"]: item for path in sorted(raw.glob("list-[0-9][0-9][0-9].html"))
            for item in list_drugs(parse_list(path.read_bytes())[3])}


def cached_handbooks(raw):
    from pypdf import PdfReader

    citations, digests = defaultdict(set), {}
    for year, url, start, stop in (
        (2017, CLASS_REFERENCE_2017, 19, 36), (2024, CLASS_REFERENCE_2024, 28, 47),
    ):
        path = raw / f"drug-criteria-{year}.pdf"
        if not path.exists():
            continue
        digests[url] = hashlib.sha256(path.read_bytes()).hexdigest()
        class_no = None
        for page_no, page in enumerate(PdfReader(path).pages[start - 1:stop], start=start):
            for line in (page.extract_text() or "").splitlines():
                section = re.match(r"^[✤❖]\s*(일반원칙|[0-9]{3})(?:\s|$)", line.strip())
                if section:
                    class_no = section[1]
                elif class_no and (citation := HANDBOOK_CITATION.search(line)):
                    parts = normalize_punctuation(line[:citation.start()]).split()
                    for end in range(1, len(parts) + 1):
                        head = norm_title("", " ".join(parts[:end]))
                        citations[citation[1], head].add((class_no, f"{url}#page={page_no}", line))
    return citations, digests


def cached_popup_history(raw, listed, inventory, as_of):
    history = {}
    for popup_id, metadata in listed.items():
        path = popup_path(raw, popup_id)
        notice = LIST_NOTICE.search(metadata["basis"])
        if not path.is_file() or not notice:
            continue
        payload = path.read_bytes()
        popup = parse_popup(payload, metadata)
        notice = notice[1]
        dates = popup_dates(popup, notice)
        effective = next(iter(dates)) if len(dates) == 1 else None
        if not dates:
            effective = inventory.get(popup_id, {}).get("effective")
        if not date_ok(effective) or effective > as_of:
            continue
        history[popup_id] = {
            "popup_id": popup_id, "notice_no": notice, "effective": effective, "title": popup["title"],
            "history": popup["history"], "ending": popup["superseded"],
        }
    return history


def cached_inventory(data):
    path = data / PORTAL / "drug_items.json"
    if not path.exists():
        return {}, {}, set()
    inventory = json.loads(path.read_text(encoding="utf-8"))
    by_popup, by_key = {}, defaultdict(list)
    for item in inventory["items"]:
        by_popup[item["id"]] = item
        by_key[item["item_id"]].append(item)
    unresolved = {item["item_id"] for item in inventory["current_reference_issues"]
                  if item["newer"] and not item["superseded"]}
    return by_popup, by_key, unresolved


def candidate_ledger(data):
    with (data / "items/mohw_drug.jsonl").open(encoding="utf-8") as handle:
        for line in handle:
            ledger = json.loads(line)
            source = ledger["source"]
            if source["publisher"] in PUBLISHERS:
                yield source["locator"].removesuffix("#.view"), ledger


META_CHARSET = re.compile(rb"<meta\b[^>]*?\bcharset\s*=\s*['\"]?([a-zA-Z0-9_.:-]+)", re.I)


def http_get(address, retries=3):
    for attempt in range(retries):
        try:
            with urlopen(Request(address, headers={"User-Agent": UA}), timeout=HTTP_TIMEOUT_SECONDS) as response:
                return response.read(), response.headers.get_content_charset()
        except HTTPError as exc:
            if exc.code in (401, 403, 429) or attempt == retries - 1:
                raise RuntimeError("HIRA 응답 요청 실패") from exc
        except OSError as exc:
            if attempt == retries - 1:
                raise RuntimeError("HIRA 응답 요청 실패") from exc
        time.sleep(2 * (attempt + 1))


def decode_cache_text(body, charset=None):
    for bom, encoding in ((codecs.BOM_UTF32_LE, "utf-32"), (codecs.BOM_UTF32_BE, "utf-32"),
                          (codecs.BOM_UTF16_LE, "utf-16"), (codecs.BOM_UTF16_BE, "utf-16"),
                          (codecs.BOM_UTF8, "utf-8-sig")):
        if body.startswith(bom):
            charset = encoding
            break
    if not charset and (meta := META_CHARSET.search(body[:1024])):
        charset = meta[1].decode("ascii")
    try:
        text = body.decode(charset or "utf-8")
    except (UnicodeError, LookupError) as exc:
        raise ValueError("HIRA 텍스트 응답의 문자 인코딩을 해석할 수 없습니다") from exc
    if "\0" in text:
        raise ValueError("HIRA 텍스트 응답의 문자 인코딩을 해석할 수 없습니다")
    return text


def validate_cache_payload(body, charset=None, *, patterns=None):
    validate_attachment_urls(body, patterns=patterns)
    if format_of(body):
        return None
    text = decode_cache_text(body, charset)
    validate_credential_urls(text)
    return text


class Cache:
    def __init__(self, root=HIRA_RAW, *, offline=False, publication=False):
        self.root = root
        self.offline = offline
        self.publication = publication
        self.next_request = 0

    def get(self, address, name, *, revision=None, refresh=False):
        if not safe_url(address) or urlsplit(address).netloc != "www.hira.or.kr":
            raise ValueError("허용되지 않는 HIRA 주소")
        path = self.root / name
        charset_path = path.with_suffix(path.suffix + ".charset.json")
        receipt_path = path.with_suffix(path.suffix + ".cache.json")
        if not self.publication and path.exists():
            return path.read_bytes()
        if self.publication and (not refresh or self.offline):
            try:
                receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
                charset = json.loads(charset_path.read_text(encoding="utf-8")) if charset_path.exists() else None
                body = path.read_bytes()
                if body and receipt == self.receipt(address, revision, body, charset):
                    return body
            except (OSError, ValueError):
                pass
        if self.offline:
            raise FileNotFoundError(f"HIRA 원본 캐시가 없거나 검증에 실패했습니다 ({name})")
        time.sleep(max(0, self.next_request - time.monotonic()))
        self.next_request = time.monotonic() + 1
        response = http_get(address)
        body, charset = response if isinstance(response, tuple) else (response, None)
        text = validate_cache_payload(body, charset)
        charset = codecs.lookup(charset).name if text is not None and charset else None
        if not body or (self.publication and path.suffix in {".bin", ".pdf"} and not format_of(body)):
            raise ValueError(f"HIRA 원본 형식을 확인할 수 없습니다 ({name})")
        write_bytes(path, body)
        if charset:
            write_checked_json(charset_path, charset)
        else:
            charset_path.unlink(missing_ok=True)
        if self.publication:
            write_checked_json(receipt_path, self.receipt(address, revision, body, charset))
        return body

    @staticmethod
    def receipt(address, revision, body, charset):
        return {"url": address, "revision": revision, "bytes": len(body),
                "sha256": hashlib.sha256(body).hexdigest(), "charset": charset}

    def html(self, address, name, *, revision=None, refresh=False):
        body = self.get(address, name, revision=revision, refresh=refresh)
        path = self.root / name
        metadata = path.with_suffix(path.suffix + ".charset.json")
        charset = json.loads(metadata.read_text(encoding="utf-8")) if metadata.exists() else None
        return decode_cache_text(body, charset)


def format_of(body):
    if body.startswith(b"%PDF-"):
        return "pdf"
    if body.startswith((OLE_SIGNATURE, b"HWP Document File V3.00 ")):
        return "hwp"
    if body.startswith(b"PK\x03\x04"):
        from io import BytesIO
        from zipfile import BadZipFile, ZipFile

        try:
            with ZipFile(BytesIO(body)) as archive:
                names = archive.namelist()
        except BadZipFile:
            return None
        return "hwpx" if "Contents/content.hpf" in names else "zip"
    return None
