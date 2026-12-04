import json
import os
import re
import tempfile
import time
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from html import unescape
from pathlib import Path

BASE = Path(__file__).resolve().parent
DATA = BASE / "data"
RAW = DATA / "raw"
DB_PATH = DATA / "criteria.db"

OC = os.environ.get("LAW_OC")

RULE_NAME = "요양급여의 적용기준 및 방법에 관한 세부사항(약제)"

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


def today_kst() -> str:
    return datetime.now(timezone(timedelta(hours=9))).strftime("%Y%m%d")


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
    with tempfile.NamedTemporaryFile(
        "w", encoding="utf-8", dir=path.parent, prefix=".json-", suffix=".tmp", delete=False,
    ) as tmp:
        json.dump(value, tmp, ensure_ascii=False, indent=1)
        tmp.write("\n")
        temp_name = tmp.name
    os.replace(temp_name, path)


def require_oc() -> str:
    if not OC:
        raise RuntimeError("LAW_OC 환경 변수를 설정해야 합니다")
    return OC


def has_credential_query(url: str) -> bool:
    """URL에 사용자 정보나 인증정보 쿼리 키가 있거나 해석할 수 없으면 True."""
    for candidate in (url, unescape(url)):
        if "law_oc" in candidate.casefold():
            return True
        try:
            parts = urllib.parse.urlsplit(candidate)
            if parts.username is not None:
                return True
            query = urllib.parse.parse_qsl(parts.query, keep_blank_values=True)
        except ValueError:
            return True
        if any(key.casefold() in CREDENTIAL_QUERY_KEYS for key, _ in query):
            return True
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
    parts = urllib.parse.urlsplit(url)
    query = urllib.parse.parse_qsl(parts.query, keep_blank_values=True)
    safe_query = [
        (key, value)
        for key, value in query
        if key.casefold() not in CREDENTIAL_QUERY_KEYS
    ]
    return urllib.parse.urlunsplit(
        (parts.scheme, parts.netloc, parts.path, urllib.parse.urlencode(safe_query), "")
    )


def redact_url(url: str) -> str:
    if not url.startswith(("http://", "https://")):
        return re.sub(
            r"https?://[^\s'\"<>]+",
            lambda match: redact_url(match.group(0)),
            url,
        )
    parts = urllib.parse.urlsplit(url)
    if not parts.query:
        return urllib.parse.urlunsplit((parts.scheme, parts.netloc, parts.path, "", ""))
    keys = [key for key, _ in urllib.parse.parse_qsl(parts.query, keep_blank_values=True)]
    query = urllib.parse.urlencode([(key, "[REDACTED]") for key in keys])
    return urllib.parse.urlunsplit((parts.scheme, parts.netloc, parts.path, query, ""))


def redact_text(text: str) -> str:
    text = redact_url(text)
    return re.sub(
        r"(?i)\b(oc|api_key|apikey|key|token|access_token)=([^&\s'\"<>]+)",
        r"\1=[REDACTED]",
        text,
    )


# 소켓 단위 대기 시간. 해외 IP 차단으로 응답이 아예 없을 때 60초×3회가 호출마다 쌍여 30분을 낭비했다.
HTTP_TIMEOUT_SECONDS = 15


def http_get(url: str, params: dict | None = None, retries: int = 3) -> bytes:
    if params:
        url = url + ("&" if "?" in url else "?") + urllib.parse.urlencode(params)
    last = None
    for i in range(retries):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA, "Referer": "https://www.law.go.kr/"})
            with urllib.request.urlopen(req, timeout=HTTP_TIMEOUT_SECONDS) as r:
                return r.read()
        except Exception as e:  # noqa: BLE001
            last = e
            time.sleep(2 * (i + 1))
    raise RuntimeError(f"GET 요청 실패: {redact_url(url)}: {redact_text(str(last))}")


def api_json(target_url: str, params: dict) -> dict:
    raw = http_get(target_url, params)
    return json.loads(raw.decode("utf-8"))
