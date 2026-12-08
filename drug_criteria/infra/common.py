import hashlib
import json
import os
import re
import tempfile
import time
from urllib.error import HTTPError, URLError
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from html import unescape
from http.client import IncompleteRead
from pathlib import Path
from ssl import SSLCertVerificationError

from drug_criteria.contracts.paths import BASE, DATA, DB_PATH, RAW


OC = os.environ.get("LAW_OC")
RULE_NAME = "요양급여의 적용기준 및 방법에 관한 세부사항(약제)"
LAW_ATTACHMENT_FORMAT_RANK = {"hwpx": 0, "hwp": 1, "pdf": 2}
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) drug-criteria-tracker/1.0"
DATE_YYYYMMDD = re.compile(r"^\d{8}$")
# URL 쿼리에 나타나면 인증정보로 간주하는 키. 저장·게시되는 모든 URL 검사가 이 집합 하나를 쓴다.
CREDENTIAL_QUERY_KEYS = frozenset({
    "oc", "law_oc", "api_key", "apikey", "key", "servicekey", "data_go_key", "token", "access_token",
})
_URL_CANDIDATE = re.compile(
    r"""https?://[^\s<>"']+|//(?:[a-z0-9]|\[[a-f0-9:])[^\s<>"']*|[^\s<>"'=?]*\?[^\s<>"']*""", re.I,
)
_URL_ATTRIBUTE = re.compile(
    r"""\b(href|xlink:href|src|srcset|imagesrcset|action|formaction|poster|cite|data|ping|"""
    r"""background|longdesc|usemap|manifest|profile|archive|codebase|classid|dynsrc|lowsrc|"""
    r"""itemid|itemtype|url)\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s<>"'`]+))""", re.I,
)
_HTML_ENTITY = re.compile(r"&(?:#(?:[xX][0-9a-fA-F]+|[0-9]+);?|[^\t\n\f <&#;]{1,32};?)")
_URL_CONTROLS = str.maketrans("", "", "\t\n\r")
_URL_LIST_ATTRIBUTES = {"srcset", "imagesrcset", "ping", "archive", "itemtype"}
_URL_ENTITY = re.compile(
    r"&(?:#(?:[xX][0-9a-fA-F]+|[0-9]+);?|[a-zA-Z][a-zA-Z0-9]*;|(?:amp|AMP)(?![a-zA-Z0-9=]))"
)
_CREDENTIAL_KEYS = "|".join(sorted(CREDENTIAL_QUERY_KEYS))
_JSON_CREDENTIAL = re.compile(
    rf'("(?:{_CREDENTIAL_KEYS})"\s*:\s*)("(?:[^"\\]|\\.)*"|true|false|null|-?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?)',
    re.IGNORECASE,
)


def today_kst() -> str:
    return datetime.now(timezone(timedelta(hours=9))).strftime("%Y%m%d")


def validate_notice_dates(version: dict) -> None:
    if not isinstance(version, dict):
        raise ValueError("고시 정보가 표준 구조에 맞지 않습니다")
    for field in ("발령일자", "시행일자"):
        value = version.get(field)
        try:
            if not isinstance(value, str) or not re.fullmatch(r"[0-9]{8}", value):
                raise ValueError
            datetime.strptime(value, "%Y%m%d")
        except ValueError:
            raise ValueError(f"{field}는 유효한 YYYYMMDD 날짜여야 합니다") from None


def parse_changes_since(value: str) -> str:
    """엄격한 YYYYMMDD 형식과 미래 날짜 여부를 검증한다."""
    if not DATE_YYYYMMDD.fullmatch(value):
        raise ValueError("--changes-since는 YYYYMMDD 형식이어야 합니다")
    try:
        datetime.strptime(value, "%Y%m%d")
    except ValueError as exc:
        raise ValueError("--changes-since는 유효한 날짜여야 합니다") from exc
    if value > today_kst():
        raise ValueError("--changes-since는 오늘 이후일 수 없습니다")
    return value


def atomic_json(path: Path, value: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp_path = None
    try:
        with tempfile.NamedTemporaryFile(
            "w", encoding="utf-8", dir=path.parent, prefix=".json-", suffix=".tmp", delete=False,
        ) as tmp:
            temp_path = Path(tmp.name)
            json.dump(value, tmp, ensure_ascii=False, indent=1)
            tmp.write("\n")
        os.replace(temp_path, path)
    finally:
        if temp_path is not None:
            temp_path.unlink(missing_ok=True)


def file_sha256(path: Path) -> str:
    with path.open("rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest()


def require_oc() -> str:
    if not OC:
        raise RuntimeError("LAW_OC 환경 변수를 설정해야 합니다")
    return OC


def attachment_role(name: str) -> str:
    normalized = name.lower()
    checks = (
        ("comparison", ("신구", "대비", "비교", "대조", "comparison")),
        ("transition", ("경과", "transition")),
        ("reason", ("개정이유", "제개정이유", "이유서", "reason")),
        ("qa", ("질의", "응답", "q&a", "qa", "문답")),
        ("annex", ("별지", "별첨", "부록", "annex")),
        ("notice", ("고시", "공고", "notice")),
    )
    return next((role for role, terms in checks if any(term in normalized for term in terms)), "other")


def supported_attachment_type(attachment: dict, *, extra_formats=()) -> bool:
    return ((attachment["format"] in LAW_ATTACHMENT_FORMAT_RANK or attachment["format"] in extra_formats)
            and isinstance(attachment["original_name"], str)
            and attachment["role"] == attachment_role(attachment["original_name"]))


def parse_url_query(url: str, *, decode_html: bool = True) -> tuple[urllib.parse.SplitResult, list[tuple[str, str]]]:
    if decode_html:
        url = _URL_ENTITY.sub(lambda entity: unescape(entity[0]), url)
    parts = urllib.parse.urlsplit(url)
    return parts, urllib.parse.parse_qsl(parts.query, keep_blank_values=True)


def has_credential_query(url: str) -> bool:
    if not isinstance(url, str):
        return True
    try:
        for candidate, decode_html in ((url, False), (url, True), (unescape(url), False)):
            parts, query = parse_url_query(candidate, decode_html=decode_html)
            if ("@" in parts.netloc or "law_oc" in candidate.casefold() or "law_oc" in parts.geturl().casefold()
                    or any(key.casefold() in CREDENTIAL_QUERY_KEYS for key, _ in query)):
                return True
    except ValueError:
        return True
    return False


def is_official_https_url(url: object, domain: str, *, subdomains: bool = False) -> bool:
    if not isinstance(url, str) or re.search(r"[\\\s\x00-\x1f\x7f]", url):
        return False
    try:
        parts = urllib.parse.urlsplit(url)
        host = parts.hostname or ""
        allowed_host = host in {domain, f"www.{domain}"} or (subdomains and host.endswith(f".{domain}"))
        return (parts.scheme == "https" and allowed_host
                and parts.netloc.lower() in {host, f"{host}:443"}
                and (subdomains or parts.port is None)
                and not has_credential_query(url))
    except ValueError:
        return False


def validate_credential_urls(text: str, *, replacement: str | None = None, direct: bool = False) -> str:
    """Inspect absolute and relative URL references in a field or text response."""
    def unsafe_spans(value):
        for match in _URL_ATTRIBUTE.finditer(value):
            group = match.lastindex
            if match[1].lower() in _URL_LIST_ATTRIBUTES:
                offset = match.start(group)
                for entry in re.finditer(r"[^\s,]+", match[group]):
                    if has_credential_query(entry[0]):
                        yield offset + entry.start(), offset + entry.end()
            elif has_credential_query(match[group]):
                yield match.span(group)
        for match in _URL_CANDIDATE.finditer(value):
            if has_credential_query(match[0]):
                yield match.span()

    def inspect(value):
        return [(0, len(value))] if direct and has_credential_query(value) else list(unsafe_spans(value))

    spans = inspect(text)
    decoded = unescape(text)
    for value, decode in ((text, False), (decoded, True)):
        if decode and value == text:
            continue
        stripped = value.translate(_URL_CONTROLS)
        for candidate, strip in ((value, False), (stripped, True)):
            if candidate == text or (strip and candidate == value):
                continue
            rejected = inspect(candidate)
            if not rejected:
                continue
            offsets = []
            start = 0
            if decode:
                for entity in _HTML_ENTITY.finditer(text):
                    offsets.extend((i, i + 1) for i in range(start, entity.start()))
                    offsets.extend([entity.span()] * len(unescape(entity[0])))
                    start = entity.end()
            offsets.extend((i, i + 1) for i in range(start, len(text)))
            if strip:
                offsets = [offset for char, offset in zip(value, offsets, strict=True)
                           if ord(char) not in _URL_CONTROLS]
            spans.extend((offsets[first][0], offsets[last - 1][1]) for first, last in rejected)
    if not spans:
        return text
    if replacement is None:
        raise ValueError("저장 자료에 인증정보가 포함된 URL이 있습니다")
    output, end = [], 0
    for first, last in sorted(spans):
        if first >= end:
            output.extend((text[end:first], replacement))
        end = max(end, last)
    return "".join([*output, text[end:]])


def validate_mfds_source(record: dict) -> None:
    if "source_url" not in record:
        return
    url = record["source_url"]
    try:
        if not isinstance(url, str) or not url.startswith("https://"):
            raise ValueError
        for candidate in (url, unescape(url)):
            parts = urllib.parse.urlsplit(candidate)
            authority = re.fullmatch(r"(\[[0-9a-fA-F:.]+\]|[^:\[\]]+)(?::([0-9]*))?", parts.netloc)
            if not authority or parts.username is not None or (authority[2] and int(authority[2]) > 65535):
                raise ValueError
            host = authority[1]
            if not host.startswith("["):
                labels = host.encode("idna").decode("ascii").removesuffix(".").split(".")
                if any(not re.fullmatch(r"[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?", label) for label in labels):
                    raise ValueError
        validate_credential_urls(url, direct=True)
    except ValueError:
        raise ValueError("출처 URL 형식이 잘못되었거나 인증정보가 들어 있습니다") from None


def validate_credential_fields(value, *, replacement: str | None = None, direct: bool = False):
    """Apply the same URL rules to nested persisted data."""
    if isinstance(value, dict):
        return {
            key: validate_credential_fields(child, replacement=replacement,
                                            direct=isinstance(key, str) and (key == "url" or key.endswith("_url")))
            for key, child in value.items()
        }
    if isinstance(value, (list, tuple)):
        return [validate_credential_fields(child, replacement=replacement, direct=direct) for child in value]
    if isinstance(value, str):
        return validate_credential_urls(value, replacement=replacement, direct=direct)
    return value


def credential_free_url(url: str) -> str:
    parts, query = parse_url_query(url)
    safe_query = [
        (key, value)
        for key, value in query
        if key.casefold() not in CREDENTIAL_QUERY_KEYS
    ]
    safe = urllib.parse.urlunsplit(
        (parts.scheme, parts.netloc.rsplit("@", 1)[-1], parts.path, urllib.parse.urlencode(safe_query), "")
    )
    if has_credential_query(safe):
        raise ValueError("저장 URL에서 인증정보를 제거할 수 없습니다")
    return safe


def redact_url(url: str) -> str:
    if not url.lower().startswith(("http://", "https://", "//")):
        return re.sub(r"""(?:https?:)?//[^\s'"<>]+""", lambda match: redact_url(match[0]), url, flags=re.I)
    try:
        parts, query = parse_url_query(url)
    except ValueError:
        return "[REDACTED]"
    safe_query = urllib.parse.urlencode([(key, "[REDACTED]") for key, _ in query])
    return urllib.parse.urlunsplit((parts.scheme, parts.netloc.rsplit("@", 1)[-1], parts.path, safe_query, ""))


def redact_text(text: str, *, secret: str = "") -> str:
    text = _JSON_CREDENTIAL.sub(r'\1"[REDACTED]"', text)
    if secret:
        text = text.replace(secret, "[REDACTED]")
    text = redact_url(text)
    return re.sub(
        rf"(?i)\b({_CREDENTIAL_KEYS})=([^&\s'\"<>]+)",
        r"\1=[REDACTED]",
        text,
    )


# 소켓 단위 대기 시간. 해외 IP 차단으로 응답이 아예 없을 때 60초×3회가 호출마다 쌍여 30분을 낭비했다.
HTTP_TIMEOUT_SECONDS = 15


HTTP_VALIDATORS = {"ETag": "If-None-Match", "Last-Modified": "If-Modified-Since"}


def checked_validators(values):
    if (not isinstance(values, dict)
            or any(key not in HTTP_VALIDATORS.values() or not isinstance(value, str)
                   or not re.fullmatch(r"[ -~]{1,512}", value) for key, value in values.items())):
        raise ValueError("HTTP 첨부 검증자 형식이 올바르지 않습니다")
    validate_credential_urls(str(values))
    return values


def response_validators(headers):
    try:
        return checked_validators({request: value for header, request in HTTP_VALIDATORS.items()
                                   if (value := headers.get(header))})
    except ValueError:
        return {}


class TransportError(RuntimeError):
    def __init__(self, message, reason, status=None):
        super().__init__(f"{message} ({reason})")
        self.reason = reason
        self.status = status


def transport_error(error, message):
    if isinstance(error, HTTPError):
        if error.code == 429 or 500 <= error.code < 600:
            return TransportError(message, f"HTTP {error.code}", error.code)
        return None
    cause = error.reason if isinstance(error, URLError) else error
    if isinstance(cause, IncompleteRead):
        return TransportError(message, "응답 본문 전송 중단")
    if isinstance(cause, TimeoutError):
        return TransportError(message, "응답 시간 초과")
    if isinstance(cause, ConnectionError) or (
        isinstance(error, URLError) and not isinstance(cause, SSLCertVerificationError)
    ):
        return TransportError(message, "연결 실패")
    return None


def http_get(url: str, params: dict | None = None, retries: int = 3, *,
             conditional=None, include_validators=False, timeout=None):
    if params:
        url = url + ("&" if "?" in url else "?") + urllib.parse.urlencode(params)
    last = None
    for i in range(retries):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA, "Referer": "https://www.law.go.kr/",
                                                        **(conditional or {})})
            with urllib.request.urlopen(req, timeout=timeout if timeout is not None else HTTP_TIMEOUT_SECONDS) as r:
                body = r.read()
                return (body, response_validators(r.headers)) if include_validators else body
        except Exception as e:  # noqa: BLE001
            if isinstance(e, HTTPError) and e.code == 304 and conditional:
                return None
            last = e
            if i + 1 < retries:
                time.sleep(2 * (i + 1))
    if error := transport_error(last, "GET 요청 실패"):
        raise error from None
    raise RuntimeError(f"GET 요청 실패: {redact_url(url)}: {redact_text(str(last))}")


def api_json(target_url: str, params: dict) -> dict:
    raw = http_get(target_url, params)
    return json.loads(raw.decode("utf-8"))
