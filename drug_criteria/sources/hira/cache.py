import codecs
import hashlib
import json
import os
import re
import time
from calendar import monthrange
from collections import defaultdict
from datetime import date
from http.client import HTTPException
from urllib.parse import urlsplit
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from drug_criteria.contracts.criteria_constants import norm_title
from drug_criteria.contracts.research_paths import HIRA_RAW
from drug_criteria.contracts.text_normalization import normalize_punctuation
from drug_criteria.infra.attachment_refresh import AttachmentRefresh
from drug_criteria.infra.attachment_urls import OLE_SIGNATURE, validate_attachment_urls
from drug_criteria.infra.checked_files import safe_url, write_bytes, write_checked_json
from drug_criteria.infra.common import (
    HTTP_TIMEOUT_SECONDS, UA, TransportError, checked_validators, response_validators, today_kst,
    transport_error, validate_credential_urls,
)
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


def http_get(address, retries=3, *, conditional=None, include_validators=False):
    headers = {"User-Agent": UA, **(conditional or {})}
    for attempt in range(retries):
        try:
            with urlopen(Request(address, headers=headers), timeout=HTTP_TIMEOUT_SECONDS) as response:
                result = response.read(), response.headers.get_content_charset()
                if include_validators:
                    return (*result, response_validators(response.headers))
                return result
        except (OSError, HTTPException) as exc:
            status = exc.code if isinstance(exc, HTTPError) else None
            if status == 304 and conditional:
                return None
            if status in (401, 403, 429) or attempt == retries - 1:
                if error := transport_error(exc, "HIRA 응답 요청 실패"):
                    raise error from None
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
        self.served = {}
        today = date.fromisoformat(today_kst())
        self.attachments = AttachmentRefresh(today)
        self.cutoff = today.replace(year=today.year - 2,
                                    day=min(today.day, monthrange(today.year - 2, today.month)[1]))
        self.rotation = int(os.environ.get("GITHUB_RUN_NUMBER") or today.toordinal()) % 7

    def refresh_notice(self, row):
        identity = row["id"]
        posted = row.get("posted")
        return (not posted or posted >= self.cutoff.strftime("%Y%m%d")
                or int(hashlib.sha256(identity.encode()).hexdigest(), 16) % 7 == self.rotation)

    def get(self, address, name, *, revision=None, refresh=False, validate=None, missing_ok=False,
            attachment_date=None, pinned_sha256=None, force=False, notice_id=None):
        if not safe_url(address) or urlsplit(address).netloc != "www.hira.or.kr":
            raise ValueError("허용되지 않는 HIRA 주소")
        path = self.root / name
        charset_path = path.with_suffix(path.suffix + ".charset.json")
        receipt_path = path.with_suffix(path.suffix + ".cache.json")
        self.served[name] = "cache"
        if not self.publication and path.exists():
            return path.read_bytes()

        attachment = attachment_date is not None or pinned_sha256 is not None

        def checked(body, charset):
            text = validate_cache_payload(body, charset)
            if not body or (self.publication and path.suffix in {".bin", ".pdf"} and not format_of(body)
                            and not (missing_ok and missing_attachment(text))):
                raise ValueError(f"HIRA 원본 형식을 확인할 수 없습니다 ({name})")
            if validate is not None:
                validate(text)
            return codecs.lookup(charset).name if text is not None and charset else None

        conditional = {}
        reason = None
        cached = None
        revision_changed = False
        if self.publication:
            try:
                receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
                charset = json.loads(charset_path.read_text(encoding="utf-8")) if charset_path.exists() else None
                body = path.read_bytes()
                validators = checked_validators(receipt.pop("validators", {}))
                saved_revision = receipt.get("revision")
                if (receipt != self.receipt(address, saved_revision, body, charset)
                        or (pinned_sha256 and receipt["sha256"] != pinned_sha256)):
                    raise ValueError("HIRA 캐시 검증 정보가 일치하지 않습니다")
                checked(body, charset)
                revision_changed = saved_revision != revision
                if not revision_changed or attachment:
                    cached = receipt
                    conditional = {} if force or revision_changed else validators
                    if attachment and not self.offline:
                        reason = ("changed" if revision_changed else
                                  self.attachments.reason(f"hira/{name}/{address}", attachment_date, conditional))
                    if not revision_changed and (self.offline or not (refresh or force or conditional or reason)):
                        return body
            except (OSError, AttributeError, TypeError, ValueError):
                conditional = {}

        if self.offline:
            raise FileNotFoundError(f"HIRA 원본 캐시가 없거나 검증에 실패했습니다 ({name})")
        detail_refresh = notice_id is not None and cached is not None
        self.attachments.details += detail_refresh
        self.attachments.requested(reason)
        rejected = None
        for attempt in range(3 if self.publication else 1):
            time.sleep(max(0, self.next_request - time.monotonic()))
            self.next_request = time.monotonic() + 1
            try:
                response = (http_get(address, conditional=conditional, include_validators=True)
                            if self.publication else http_get(address))
            except TransportError as exc:
                if detail_refresh or reason:
                    fallback = attempt == 0 and not revision_changed
                    identity = f"심평원 상세 {notice_id}" if detail_refresh else f"심평원 첨부 {name}"
                    self.attachments.transport_failed(identity, exc, fallback=fallback)
                    if fallback:
                        return body
                if rejected is not None:
                    raise rejected from None
                raise
            if response is None and conditional:
                self.served[name] = "revalidated"
                return body
            if isinstance(response, tuple):
                incoming, encoding, *validators = response
            else:
                incoming, encoding, validators = response, None, []
            self.attachments.received(reason, len(incoming))
            try:
                encoding = checked(incoming, encoding)
                metadata = self.receipt(address, revision, incoming, encoding)
                if validators and validators[0]:
                    metadata["validators"] = checked_validators(validators[0])
                break
            except ValueError as exc:
                if attempt == 2 or not self.publication:
                    raise
                rejected = exc
                conditional = {}
        if pinned_sha256 and metadata["sha256"] != pinned_sha256:
            raise ValueError(f"심평원 책자 원본이 검토된 해시와 달라 재검토가 필요합니다 ({name})")
        if cached is not None and attachment and cached["sha256"] != metadata["sha256"]:
            print(f"심평원 첨부 원본 변경 ({name})", flush=True)
        if cached is None or cached["sha256"] != metadata["sha256"]:
            write_bytes(path, incoming)
        if encoding:
            write_checked_json(charset_path, encoding)
        else:
            charset_path.unlink(missing_ok=True)
        if self.publication:
            write_checked_json(receipt_path, metadata)
        self.served[name] = "network"
        return incoming

    @staticmethod
    def receipt(address, revision, body, charset):
        return {"url": address, "revision": revision, "bytes": len(body),
                "sha256": hashlib.sha256(body).hexdigest(), "charset": charset}

    def html(self, address, name, **options):
        body = self.get(address, name, **options)
        path = self.root / name
        metadata = path.with_suffix(path.suffix + ".charset.json")
        charset = json.loads(metadata.read_text(encoding="utf-8")) if metadata.exists() else None
        return decode_cache_text(body, charset)


def missing_attachment(text):
    return bool(text and re.fullmatch(
        r'<script type="text/javascript">\s*alert\("등록된 파일이 없습니다"\);\s*history\.go\(-1\);\s*</script>',
        text.strip(),
    ))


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
