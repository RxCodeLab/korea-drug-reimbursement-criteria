"""공공데이터포털 의약품 제품 허가정보 수집기.

전량 열거(조건 없는 질의를 pageNo로 넘기며 numOfRows=500씩 받는다)로 받은 품목을 전부
data/mfds/items/<ITEM_SEQ>.json에 개정 이력과 함께 병합한다(--full, 최초 구축·주간
재구축). 평일 실행은 변경일자 구간 질의(collect_changed)로 받은 변경분을 마찬가지로
전부 반영한다. 급여기준 고시와 무관해도(급여 대상이 아니어도) 식약처 허가 품목이면
수집·게시 대상이다 — 예전에는 `mfds_match`로 고시 검색어와 로컬 매칭된 품목만 걸렀지만,
슈글렛정(ipragliflozin)처럼 성분명이 고시 제목이 아니라 본문 표에만 등장하는 경우
검색어 자체가 안 만들어져 5,948품목이 누락되는 문제가 있었다. `mfds_match`는 고시
검색어와 품목을 잇는 별도 용도로 남겨 두었을 뿐, 이 수집기는 더 이상 임포트하지 않는다.
DATA_GO_KEY가 없으면 한 줄 안내 후 건너뛴다.
"""

import argparse
import hashlib
import html
import json
import os
import re
import tempfile
import time
import urllib.parse
import xml.etree.ElementTree as ET
from collections.abc import Iterable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from html.parser import HTMLParser
from pathlib import Path
from threading import Lock
from time import perf_counter

from common import (
    DATA, DATE_YYYYMMDD, atomic_json, http_get, parse_changes_since, redact_text, today_kst,
)

API_URL = "https://apis.data.go.kr/1471000/DrugPrdtPrmsnInfoService07/getDrugPrdtPrmsnDtlInq06"
DETAIL_URL = "https://nedrug.mfds.go.kr/pbp/CCBBB01/getItemDetail"
HISTORY_URL = "https://nedrug.mfds.go.kr/pbp/CCBBB01/getItemChangeHistList"
NORMALIZED_DIR = DATA / "normalized"
ITEMS_DIR = DATA / "mfds" / "items"
SCHEMA_VERSION = 1
DEFAULT_PAGE_SIZE = 100
DEFAULT_INCREMENTAL_WORKERS = 8
# 요청 간 대기 없음. 차단이 잦아지면 이 값을 올려 완화한다(예: 0.3).
REQUEST_SLEEP = 0.0
RESULT_OK = "00"
HISTORY_FAILURE_LIMIT = 5
# 변경분 처리 뒤 이력이 없는 기존 품목을 실행당 이만큼 더 백필한다. 실패한 품목이 변경분에 다시
# 나타나지 않으면 영원히 방치되던 문제를 막는다.
DEFAULT_HISTORY_BACKFILL_LIMIT = 200
# 공공데이터포털 numOfRows 상한(1000 이상은 코드=11 오류). 전량 열거는 이 값으로 42,985건을 86회 호출로 받는다(실측).
UNIVERSE_PAGE_SIZE = 500

CLASS_HEADER = re.compile(r"^\[[^\]]*\]\s*")
PUMMYEONG = re.compile(r"\(\s*품명\s*[:∶]?\s*([^)]*)\)")
ATTACHMENT_NAME = re.compile(r"\.(hwpx?|pdf|docx?|xlsx?|zip|txt)$", re.IGNORECASE)
WHITESPACE = re.compile(r"\s+")
LATIN = re.compile(r"[A-Za-z0-9]")
FORM_SUFFIX = re.compile(
    r"\s+(?:경구제|주사제|외용제|흡입제|점안제|비강분무제|좌제|연고제|액제|패취제|서방형제제)$"
)
DEFAULT_USAGE_HISTORY_BACKFILL_LIMIT = 200
CAUTIONS_PATH = DATA / "cautions" / "cautions.jsonl"
HISTORY_TABLE_ID = "hist_list"
HISTORY_ONCLICK = re.compile(r"detailHist\(\s*'([^']+)'\s*,\s*'(\d{4}-\d{2}-\d{2})'")


@dataclass(frozen=True)
class DocSpec:
    doc_type: str
    revisions: str
    text: str
    doc_id: str
    fetched_at: str
    history_revision: str


EE = DocSpec("EE", "revisions", "ee_text", "ee_doc_id", "history_fetched_at", "history_revision")
UD = DocSpec("UD", "usage_revisions", "text", "doc_id", "usage_history_fetched_at", "usage_history_revision")
DOC_SPECS = (EE, UD)


def now_utc() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


# 표 구조(및 다른 블록 요소)의 셀 경계에서 텍스트가 그냥 붙어버리면("a"+"b"->"ab") 읽을 수 없다.
# 이 태그들의 시작/끝에서는 구분 공백을 하나 넣는다. WHITESPACE.sub(" ", ...)가 뒤에서 중복 공백을
# 하나로 접으므로 여기서 공백을 남발해도 결과에 이중 공백이 남지 않는다.
_BLOCK_TAGS = frozenset({
    "p", "div", "br", "li", "tr", "td", "th",
    "table", "thead", "tbody", "tfoot", "ul", "ol", "section",
})


class _TextCollector(HTMLParser):
    """HTML/엔티티가 섞인 조각에서 사람이 읽는 텍스트만 뽑아낸다.

    `HTMLParser(convert_charrefs=True)`는 원문을 한 번만 훑으면서 진짜 태그(`<sub>`,
    `<span style="...">`, `<tr>` 등)와 엔티티(`&nbsp;`, `&lt;`, `&#8226;` 등)를 동시에,
    그리고 서로 다른 규칙으로 처리한다: 태그는 토크나이저가 `<이름 ...>` 구문을 인식해야만
    태그로 잡히고, 그 바깥의 텍스트 구간 안에서만 엔티티를 유니코드 문자로 푼다. 그 결과
    `&lt;sub&gt;`처럼 이스케이프된 텍스트가 풀려서 `<sub>`라는 문자열이 되어도 이미 태그
    인식이 끝난 뒤이므로 다시 태그로 오인되지 않고, `CrCl < 30`처럼 애초에 태그 모양이 아닌
    `<`/`>`는 그대로 텍스트로 남는다. 그래서 별도의 "엔티티 해제 후 재-태그제거" 단계가 필요
    없고, 부등식이 살아남는다(실측 사례: `test_normalize_ee_keeps_inequalities_in_xml_and_html`,
    `test_parse_history_keeps_clinical_inequalities_inside_cdata`).

    `B<sub>1</sub>` 같은 인라인 서식은 내용만 남기고 공백 없이 붙여야 하므로(`B1`) 아무 것도
    끼워 넣지 않는다. 반면 `<tr>`/`<td>` 같은 블록/표 요소는 내용이 그냥 붙으면 읽을 수 없으므로
    `_BLOCK_TAGS` 시작·끝에서만 구분 공백을 하나 넣는다.
    """

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []

    def handle_data(self, data: str) -> None:
        self.parts.append(data)

    def _boundary(self, tag: str) -> None:
        if tag in _BLOCK_TAGS:
            self.parts.append(" ")

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self._boundary(tag)

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self._boundary(tag)

    def handle_endtag(self, tag: str) -> None:
        self._boundary(tag)


def _html_text(fragment: str) -> str:
    collector = _TextCollector()
    collector.feed(fragment)
    collector.close()
    return "".join(collector.parts)


def _is_xml_shaped(text: str) -> bool:
    stripped = text.lstrip()
    return stripped.startswith("<?xml") or stripped.startswith("<DOC")


def _xml_ee_parts(elem: ET.Element) -> Iterable[str]:
    """`SECTION`/`ARTICLE` 의 title 속성과 본문 텍스트(CDATA 포함)를 문서 순서로 낸다.

    최상위 `DOC title`(실측 항상 "효능효과")은 문서 종류 라벨일 뿐 적응증 본문이 아니어서 제외한다
    (이 함수는 자식부터 호출되므로 DOC 자체에서는 호출되지 않는다; normalize_ee가 root의
    자식부터 순회한다). `ARTICLE`(그리고 내용이 있는 `SECTION`) title은 진짜 항목 제목이라 포함한다.

    title도 본문 텍스트/tail도 여기서는 마크업·엔티티를 전혀 건드리지 않고 있는 그대로 낸다.
    ET가 속성값을 파싱하면서 `&lt;sub&gt;` 같은 이스케이프는 이미 리터럴 `<sub>` 문자로 풀어 주지만,
    CDATA 안의 `&nbsp;`나 진짜 `<span>` 태그는 XML 파서가 손대지 않은 채(entity 참조가 아니라
    리터럴 텍스트로) 그대로 넘어온다. 두 경우 모두 태그 제거와 엔티티 해제는 normalize_ee가
    전체를 합친 뒤 `_html_text`로 한 번에 처리한다(빈 title("")은 건너뛴다).
    """
    if elem.tag in ("SECTION", "ARTICLE"):
        title = (elem.get("title") or "").strip()
        if title:
            yield title
    if elem.text:
        yield elem.text
    for child in elem:
        yield from _xml_ee_parts(child)
        if child.tail:
            yield child.tail


def normalize_ee(raw: object) -> str:
    """효능효과 원문을 사람이 읽는 텍스트로 정규화한다.

    API가 주는 EE_DOC_DATA는 이스케이프 깊이가 균일하지 않다: 이미 유효한 XML로 온 경우
    (ARTICLE title 안의 &lt;sub&gt;는 XML 속성값 안에서 정상적으로 이스케이프된 상태) 그대로
    파싱해야 하고, 문서 전체가 한 번 더 HTML 이스케이프된 채로 온 경우 unescape 한 번을 거쳐야
    파싱된다. 그래서 원문 그대로 먼저 파싱을 시도하고, 실패할 때만 unescape 후 재시도한다.
    이 순서를 뒤집어 무조건 먼저 unescape 하면, 이미 유효한 XML의 속성값 안 &lt;sub&gt;가 진짜
    <sub> 태그로 풀려 속성값 안에서 태그가 열린 것처럼 보여 XML이 깨진다(실측 사례:
    투엑스비듀얼정 202003660).

    XML/HTML 어느 경로로 파싱하든, 조립한 본문은 마지막에 반드시 `_html_text`를 한 번만 거친다.
    `_html_text`는 `HTMLParser(convert_charrefs=True)`를 쓰므로 실제 태그(`<sub>`, `<span ...>`,
    `<tr>` 등)와 엔티티(`&nbsp;`, `&lt;`, `&#8226;` 등)를 같은 스캔에서 구분해 처리한다: 태그는
    토크나이저가 `<이름 ...>` 구문을 직접 인식할 때만 태그로 잡히고, 엔티티는 그 바깥 텍스트
    구간 안에서만 유니코드 문자로 풀린다. 그래서 `&lt;sub&gt;`가 풀려 만들어진 리터럴 `<sub>`
    문자열은(이미 태그 인식이 끝난 뒤의 결과이므로) 다시 태그로 오인되지 않고, `CrCl < 30`처럼
    애초에 태그 모양이 아닌 `<`/`>`는 그대로 텍스트로 남는다(부등식 보존 테스트 두 개가 이를
    잠근다). '태그 제거 후 엔티티 해제'나 '엔티티 해제 후 태그 제거'처럼 두 단계로 나누면 이
    프로퍼티가 깨지므로(둘 중 어느 순서든 위 문제가 재발한다) 일부러 한 파서 통과로 합쳤다.
    """
    text = str(raw or "")
    once = html.unescape(text)
    for candidate in (text, once) if once != text else (text,):
        if not _is_xml_shaped(candidate):
            continue
        try:
            parsed = ET.fromstring(candidate)
        except ET.ParseError:
            continue
        joined = " ".join(part for part in _xml_ee_parts(parsed) if part)
        return WHITESPACE.sub(" ", _html_text(joined)).strip()
    return WHITESPACE.sub(" ", _html_text(once)).strip()


def content_sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def revision_key(text: str) -> str:
    """개정 동일성 키. API 본문과 변경이력 본문은 띄어쓰기만 다르게 오는 경우가 있어(저장 품목의 1%)
    해시만 비교하면 같은 효능·효과가 개정 두 건으로 보인다. 저장 해시는 그대로 두고 비교에만 쓴다."""
    return WHITESPACE.sub("", text)


# normalize_ee의 추출 규칙이 바뀜 때마다 올린다. 저장된 레코드의 normalizer_version이 이 값보다 낮으면
# 그 레코드의 ee_text는 예전 로직이 만든 것이다. 이를 이용해 merge_item/merge_history는 "같은 EE_DOC_DATA,
# 다른 추출 결과"를 새 개정이 아니라 기존 레코드의 제자리 갱신으로 처리해, 재수집 시 가짜 개정이 쌓이는
# 것을 막는다(실측: 투엑스비듀얼정 202003660, ARTICLE title 포함 수정; v3: 본문 텍스트/CDATA 안의
# HTML 마크업과 엔티티도 정리하도록 확장 — 재수집 전수 스캔에서 <span>/<sub>/<tr> 등 태그 122건,
# &nbsp;/&lt;/&#8226; 등 미해제 엔티티 594건이 본문에 그대로 남아 있던 것을 고침).
NORMALIZER_VERSION = 3


def _normalizer_version(revision: dict) -> int:
    try:
        return int(revision.get("normalizer_version") or 0)
    except (TypeError, ValueError):
        return 0


def load_titles(normalized_dir: Path) -> list[str]:
    titles: list[str] = []
    for path in sorted(normalized_dir.glob("*.json")):
        document = json.loads(path.read_text(encoding="utf-8"))
        for entry in document.get("entries") or []:
            title = entry.get("title") if isinstance(entry, dict) else None
            if title:
                titles.append(str(title))
    return titles


def term_groups_from_titles(titles: Iterable[str]) -> list[tuple[str, list[str]]]:
    """제목 → (성분 검색어, 품명 예시 fallback) 목록.

    '(품명' 앞머리를 성분 검색어로 쓰고, 첨부파일명과 한글 분류어(일반원칙 등
    라틴 문자가 없는 앞머리)는 버린다. 품명 괄호 안 예시는 쉼표/등 기준으로 쪼개
    item_name fallback 검색어로 쓴다. 대소문자를 무시하고 중복을 제거한다.
    """
    groups: list[tuple[str, list[str]]] = []
    seen: set[str] = set()
    for title in titles:
        head = CLASS_HEADER.sub("", title.split("(품명", 1)[0])
        head = WHITESPACE.sub(" ", head).strip()
        head = FORM_SUFFIX.sub("", head)
        if not head or ATTACHMENT_NAME.search(head) or not LATIN.search(head):
            continue
        head_key = head.casefold()
        if head_key in seen:
            continue
        seen.add(head_key)
        fallbacks: list[str] = []
        for inner in PUMMYEONG.findall(title):
            for part in re.split(r"[,등]", inner):
                part = WHITESPACE.sub(" ", part).strip()
                if not part:
                    continue
                part_key = part.casefold()
                if part_key in seen:
                    continue
                seen.add(part_key)
                fallbacks.append(part)
        groups.append((head, fallbacks))
    return groups


def redact_message(service_key: str, text: object) -> str:
    message = redact_text(str(text))
    supplied = os.environ.get("DATA_GO_KEY", "")
    forms = {
        spelling
        for value in (service_key, supplied)
        for spelling in (value, urllib.parse.quote(value, safe=""), urllib.parse.quote_plus(value))
    }
    for form in forms:
        if form:
            message = message.replace(form, "[REDACTED]")
    return message


def fetch_page(service_key: str, query: dict[str, str], page_no: int, page_size: int) -> dict:
    params = {
        "serviceKey": service_key,
        "type": "json",
        "pageNo": str(page_no),
        "numOfRows": str(page_size),
        **query,
    }
    try:
        raw = http_get(API_URL, params)
    except RuntimeError as exc:
        raise RuntimeError(redact_message(service_key, exc)) from None
    try:
        payload = json.loads(raw.decode("utf-8-sig"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise RuntimeError(f"MFDS API 응답 파싱 실패: {redact_message(service_key, exc)}") from None
    envelope = payload if isinstance(payload, dict) else {}
    if isinstance(envelope.get("response"), dict):
        envelope = envelope["response"]
    header = envelope.get("header") or {}
    if header.get("resultCode") != RESULT_OK:
        raise RuntimeError(
            "MFDS API 오류: 코드={}, 메시지={}".format(
                redact_message(service_key, header.get("resultCode", "")),
                redact_message(service_key, header.get("resultMsg", "")),
            )
        )
    body = envelope.get("body")
    return body if isinstance(body, dict) else {}


def body_items(body: dict) -> list[dict]:
    items = body.get("items")
    if isinstance(items, dict) and "item" in items:
        items = items["item"]
    if isinstance(items, dict):
        return [items]
    if isinstance(items, list):
        return [item for item in items if isinstance(item, dict)]
    return []


class _HistoryTableParser(HTMLParser):
    """의약품안전나라 변경이력 페이지의 `<table id="hist_list">` 안 개정 링크를 읽는다.

    표 자체가 없으면 차단·점검 페이지거나 마크업이 바뀜 것이므로 호출자가 실패로 처리한다.
    """

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.table_found = False
        self._depth = 0
        self.entries: list[tuple[str, str, str]] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attributes = dict(attrs)
        if tag == "table":
            if attributes.get("id") == HISTORY_TABLE_ID:
                self.table_found = True
                self._depth = 1
            elif self._depth:
                self._depth += 1
            return
        if tag == "a" and self._depth:
            document = attributes.get("data-docdata")
            onclick = HISTORY_ONCLICK.search(attributes.get("onclick") or "")
            if document is not None and onclick:
                self.entries.append((document, onclick.group(1), onclick.group(2)))

    def handle_endtag(self, tag: str) -> None:
        if tag == "table" and self._depth:
            self._depth -= 1


def parse_history(raw: bytes, item_seq: str, observed_at: str, spec: DocSpec = EE) -> list[dict]:
    try:
        source = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise RuntimeError(f"MFDS 허가이력 응답 파싱 실패: {exc}") from exc
    parser = _HistoryTableParser()
    parser.feed(source)
    parser.close()
    if not parser.table_found:
        raise RuntimeError(f"MFDS 허가이력 페이지를 인식하지 못했습니다(변경이력 표 없음): itemSeq={item_seq}")
    revisions: list[dict] = []
    seen: set[str] = set()
    for document, official_id, official_date in parser.entries:
        text = normalize_ee(document)
        digest = content_sha256(text)
        if digest in seen:
            continue
        seen.add(digest)
        revisions.append({
            "revision_id": f"{item_seq}-{digest[:8]}",
            "content_sha256": digest,
            spec.text: text,
            spec.doc_id: official_id,
            "normalizer_version": NORMALIZER_VERSION,
            "official_revision_date": official_date if spec is EE else official_date.replace("-", ""),
            "first_observed_at": observed_at,
            "last_observed_at": observed_at,
        })
    return revisions


def fetch_history(item_seq: str, observed_at: str, spec: DocSpec = EE) -> list[dict]:
    raw = http_get(HISTORY_URL, {"itemSeq": item_seq, "docType": spec.doc_type, "page": "1"})
    time.sleep(REQUEST_SLEEP)
    return parse_history(raw, item_seq, observed_at, spec)


def _conflicting_rows(row: dict, previous: dict, seq: str, doc_types: tuple[str, ...]) -> bool:
    return row != previous and (
        scalar_fields(row, seq) != scalar_fields(previous, seq)
        or any(
            str(row.get(f"{doc_type}_DOC_ID") or "").strip()
            != str(previous.get(f"{doc_type}_DOC_ID") or "").strip()
            or normalize_ee(row.get(f"{doc_type}_DOC_DATA"))
            != normalize_ee(previous.get(f"{doc_type}_DOC_DATA"))
            for doc_type in doc_types
        )
    )


def _page_total(body: dict, previous: int | None) -> int:
    count = str(body.get("totalCount", ""))
    if not re.fullmatch(r"[0-9]+", count):
        raise RuntimeError("MFDS API 응답에 유효한 전체 건수가 없습니다")
    try:
        total = int(count)
    except ValueError:
        raise RuntimeError("MFDS API 응답에 유효한 전체 건수가 없습니다") from None
    if previous is not None and total != previous:
        raise RuntimeError("MFDS API 응답의 전체 건수가 페이지 사이에 바뀌었습니다")
    return total


def collect_query(
    service_key: str, query: dict[str, str], page_size: int, max_items: int | None,
) -> list[dict]:
    """질의 조건을 totalCount에 맞춰 페이지 단위로 수집한다."""
    collected: list[dict] = []
    seen: dict[str, dict] = {}
    doc_types = tuple(spec.doc_type for spec in DOC_SPECS)
    page_no = 1
    total = None
    while True:
        body = fetch_page(service_key, query, page_no, page_size)
        time.sleep(REQUEST_SLEEP)
        rows = body_items(body)
        total = _page_total(body, total)
        before = len(collected)
        for row in rows:
            seq = str(row.get("ITEM_SEQ") or "").strip()
            if not seq:
                continue
            if seq not in seen:
                seen[seq] = row
                collected.append(row)
                continue
            if _conflicting_rows(row, seen[seq], seq, doc_types):
                raise RuntimeError("MFDS 변경분 조회에서 같은 품목의 수집 대상 데이터가 서로 다릅니다")
        if len(collected) == before and (rows or total != 0):
            raise RuntimeError(f"MFDS 변경분 조회 진전 없음: pageNo={page_no}에서 새 ITEM_SEQ 0건")
        if len(collected) > total:
            raise RuntimeError("MFDS API 응답의 고유 품목 수가 전체 건수를 초과했습니다")
        if max_items is not None and len(collected) >= max_items:
            return collected[:max_items]
        if len(collected) == total:
            return collected
        if len(rows) < page_size:
            raise RuntimeError(
                f"MFDS API 응답이 불완전합니다: {len(collected)}건 수신, 전체 {total}건 ({query})"
            )
        page_no += 1


def collect_changed(
    service_key: str, start_date: str, end_date: str, page_size: int,
) -> list[dict]:
    """변경일자 구간의 품목 변경분을 받아온다.

    평일 증분은 전량 열거 대신 이 변경분 질의를 쓴다. 실측으로 확인된 제약은 호출
    인자 유무가 아니라 호출 횟수·일일 트래픽 쿼터다 — 증분 인자 없는 반복 호출이
    시간당 100회로 막힌다는 기존 주석은 실측과 다르다(86회 연속 호출에 실패 0). 이 경로는
    날짜 질의로만 잡히는 6,205건(CHANGE_DATE 공란)을 영원히 놓치므로 주 1회 전량 열거(--full)가
    따로 필요하다.
    """
    return collect_query(
        service_key,
        {"start_change_date": start_date, "end_change_date": end_date},
        page_size, None,
    )


def collect_universe(service_key: str, page_size: int = UNIVERSE_PAGE_SIZE) -> list[dict]:
    """조건 없는 질의(`{}`)로 전 품목을 열거한다.

    페이지마다 totalCount가 같고 수집한 고유 ITEM_SEQ 수가 그 값과 일치해야 한다.
    numOfRows 상한은 500(실측: 1000 이상은
    코드=11 오류). 42,985건 기준 86회 호출로 끝난다.

    종료 조건은 "빈 페이지 또는 부족한 페이지" 하나만 믿지 않는다. 범위 밖 페이지에서
    API가 꽉 찬 페이지를 계속 주면(마지막 페이지 반복, 순환, 오류 페이로드를 200으로 반환)
    무한 루프가 될 수 있고, 그 경우 건수 불일치 검사는 루프 뒤에 있어 도달하지도 못한다.
    그래서 두 가지 강제 종료 장치를 둔다:
    1) 페이지 상한 — totalCount/page_size로 기대 페이지 수를 구하고 여유를 더한다. 여유의
       최소값 2는 totalCount가 page_size의 정확한 배수일 때 정상 경로에서도 빈 페이지를
       확인하려 한 번 더 호출하는 것을 흡수하기 위함이다.
    2) 진전 없음 감지 — 한 페이지를 다 처리했는데 고유 ITEM_SEQ 수가 하나도 안 늘면
       같은 페이지 반복이나 순환으로 보고 즉시 실패한다.
    """
    collected: list[dict] = []
    seen: dict[str, dict] = {}
    doc_types = (*tuple(spec.doc_type for spec in DOC_SPECS), "NB")
    page_no = 1
    total = None
    max_pages = None
    while True:
        body = fetch_page(service_key, {}, page_no, page_size)
        time.sleep(REQUEST_SLEEP)
        rows = body_items(body)
        total = _page_total(body, total)
        if max_pages is None:
            expected_pages = max(1, -(-total // page_size))
            max_pages = expected_pages + max(2, expected_pages // 10)
        before = len(seen)
        for row in rows:
            seq = str(row.get("ITEM_SEQ") or "").strip()
            if not seq:
                continue
            if seq not in seen:
                seen[seq] = row
                collected.append(row)
            elif _conflicting_rows(row, seen[seq], seq, doc_types):
                raise RuntimeError("MFDS 전량 열거에서 같은 품목의 수집 대상 데이터가 서로 다릅니다")
        if not rows or len(rows) < page_size:
            break
        if len(seen) == before:
            raise RuntimeError(
                f"MFDS 전량 열거 진전 없음: pageNo={page_no}에서 새 ITEM_SEQ 0건 "
                f"(누적 {len(seen)}건, totalCount={total}건) — 같은 페이지 반복 또는 순환 의심"
            )
        page_no += 1
        if page_no > max_pages:
            raise RuntimeError(
                f"MFDS 전량 열거 페이지 상한 초과: pageNo={page_no} > 상한 {max_pages} "
                f"(누적 {len(seen)}건, totalCount={total}건) — 범위 밖 페이지가 정상 응답을 반환하는 것으로 의심"
            )
    if len(seen) != total:
        raise RuntimeError(
            f"MFDS 전량 열거 건수 불일치: 고유 {len(seen)}건 수집, totalCount={total}건"
        )
    return collected


def scalar_fields(item: dict, seq: str) -> dict:
    permit_date = str(item.get("ITEM_PERMIT_DATE") or "").strip()
    cancel_date = str(item.get("CANCEL_DATE") or "").strip()
    cancel_name = str(item.get("CANCEL_NAME") or "").strip()
    if not DATE_YYYYMMDD.match(permit_date):
        permit_date = ""
    return {
        "schema_version": SCHEMA_VERSION,
        "complete": True,
        "item_seq": seq,
        "item_name": str(item.get("ITEM_NAME") or "").strip(),
        "entp_name": str(item.get("ENTP_NAME") or "").strip(),
        "permit_date": permit_date,
        "cancel_date": cancel_date,
        "status": cancel_name or ("취소" if cancel_date else "정상"),
        "main_item_ingr": str(item.get("MAIN_ITEM_INGR") or "").strip(),
        "main_item_ingr_eng": str(item.get("MAIN_INGR_ENG") or "").strip(),
        "edi_code": str(item.get("EDI_CODE") or "").strip(),
        "atc_code": str(item.get("ATC_CODE") or "").strip(),
        "source_url": f"{DETAIL_URL}?itemSeq={seq}",
    }


def _api_doc_id(revision: dict, spec: DocSpec) -> str:
    return revision.get("api_doc_id", revision.get(spec.doc_id, ""))


def _history_revision(revision: dict, spec: DocSpec) -> list[str]:
    return [revision.get("content_sha256", ""), _api_doc_id(revision, spec)]


def _merge_current(spec: DocSpec, revisions: list[dict], text: str, doc_id: str, seq: str,
                   observed_at: str) -> str:
    digest = content_sha256(text)
    key = revision_key(text)
    known = next(
        (r for r in revisions if r.get("content_sha256") == digest or revision_key(str(r.get(spec.text) or "")) == key),
        None,
    )
    if (known is None and revisions and doc_id and _api_doc_id(revisions[0], spec) == doc_id
            and _normalizer_version(revisions[0]) < NORMALIZER_VERSION):
        known = revisions[0]
        known[spec.text] = text
        known["content_sha256"] = digest
        known["revision_id"] = f"{seq}-{digest[:8]}"
    if known is not None:
        status = "unchanged" if revisions[0] is known else "changed"
        known["normalizer_version"] = NORMALIZER_VERSION
        if doc_id and doc_id != _api_doc_id(known, spec):
            known.pop("api_doc_id", None)
            if doc_id != known.get(spec.doc_id):
                known.pop("official_revision_date", None)
            known[spec.doc_id] = doc_id
        else:
            known.setdefault(spec.doc_id, doc_id)
        if revisions[0] is not known:
            revisions.remove(known)
            revisions.insert(0, known)
        return status
    revisions.insert(0, {
        "revision_id": f"{seq}-{digest[:8]}",
        "content_sha256": digest,
        spec.text: text,
        spec.doc_id: doc_id,
        "normalizer_version": NORMALIZER_VERSION,
        "first_observed_at": observed_at,
        "last_observed_at": observed_at,
    })
    return "changed" if len(revisions) > 1 else "new"


def merge_item(item: dict, items_dir: Path, observed_at: str) -> str:
    return merge_item_docs(item, items_dir, observed_at)["EE"]


def merge_item_docs(item: dict, items_dir: Path, observed_at: str) -> dict[str, str]:
    seq = str(item.get("ITEM_SEQ") or "").strip()
    if not seq:
        raise RuntimeError("ITEM_SEQ가 없는 항목은 저장할 수 없습니다")
    path = items_dir / f"{seq}.json"
    existing = None
    if path.exists():
        try:
            loaded = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            loaded = None
        if isinstance(loaded, dict):
            existing = loaded
    record = scalar_fields(item, seq)
    previous = existing or {}
    metadata_changed = any(previous.get(key) != value for key, value in record.items())
    statuses: dict[str, str] = {}
    for spec in DOC_SPECS:
        old_revisions = previous.get(spec.revisions) or []
        revisions = [r.copy() for r in old_revisions if isinstance(r, dict)]
        previous_revision = _history_revision(revisions[0], spec) if revisions else None
        text = normalize_ee(item.get(f"{spec.doc_type}_DOC_DATA"))
        if spec is not EE and not text:
            statuses[spec.doc_type] = "unchanged" if revisions else "absent"
        else:
            doc_id = str(item.get(f"{spec.doc_type}_DOC_ID") or "").strip()
            statuses[spec.doc_type] = _merge_current(spec, revisions, text, doc_id, seq, observed_at)
            if revisions != old_revisions or (spec is EE and metadata_changed):
                revisions[0]["last_observed_at"] = observed_at
        fetched_at = str(previous.get(spec.fetched_at) or "").strip()
        if revisions and _history_revision(revisions[0], spec) != previous_revision:
            fetched_at = ""
        if fetched_at:
            record[spec.fetched_at] = fetched_at
            if spec.history_revision in previous:
                record[spec.history_revision] = previous[spec.history_revision]
        if revisions or spec is EE:
            record[spec.revisions] = revisions
    if record != existing:
        atomic_json(path, record)
    return statuses


def merge_history(
    item_seq: str, history: list[dict], items_dir: Path, observed_at: str | None = None, spec: DocSpec = EE,
) -> int:
    """허가이력을 병합한다.

    API가 현행으로 보고한 개정에는 official_revision_date가 없어 날짜 역순 정렬에서
    과거 개정에 밀리므로, 정렬 뒤에도 맨 앞에 오도록 고정한다. 수집 시각을
    history_fetched_at에 남겨 다음 실행이 재수집 대상을 판단하게 한다.

    같은 ee_doc_id(MFDS 허가사항 문서 식별자)를 가진 레코드가 이미 있는데 저장된
    normalizer_version이 지금보다 낮으면, 허가사항이 실제로 바뀐 게 아니라 normalize_ee
    로직이 바뀌어 같은 원문의 추출 결과만 달라진 것이다(실측: 투엑스비듀얼정 202003660).
    이 경우 새 개정을 추가하지 않고 기존 레코드의 본문만 최신 정규화 결과로 갱신해,
    재수집 때마다 가짜 개정이 쌓이는 것을 막는다. 버전이 이미 최신인데 ee_doc_id가 같고
    텍스트가 다른 경우는(예: 202107475처럼 API가 같은 순번에 다른 문서를 돌려준 사례) 실제
    개정으로 보고 새 레코드를 추가한다 — doc_id만으로 병합하면 서로 다른 개정이 뭉개진다.
    """
    path = items_dir / f"{item_seq}.json"
    item = json.loads(path.read_text(encoding="utf-8"))
    revisions = item.setdefault(spec.revisions, [])
    current = revisions[0] if revisions else None
    by_key = {revision_key(revision[spec.text]): revision for revision in revisions}
    by_doc_id = {
        str(revision.get(spec.doc_id) or "").strip(): revision
        for revision in revisions
        if str(revision.get(spec.doc_id) or "").strip() and _normalizer_version(revision) < NORMALIZER_VERSION
    }
    added = 0
    for official in history:
        official_doc_id = str(official.get(spec.doc_id) or "").strip()
        existing = by_key.get(revision_key(official[spec.text]))
        migrated = False
        if existing is None and official_doc_id:
            existing = by_doc_id.get(official_doc_id)
            migrated = existing is not None
        if existing is not None:
            if migrated:
                by_key.pop(revision_key(existing[spec.text]), None)
                existing[spec.text] = official[spec.text]
                existing["content_sha256"] = official["content_sha256"]
                existing["revision_id"] = official["revision_id"]
                existing["normalizer_version"] = official.get("normalizer_version", NORMALIZER_VERSION)
                by_key[revision_key(official[spec.text])] = existing
                by_doc_id.pop(official_doc_id, None)
            if existing.get(spec.doc_id) != official[spec.doc_id]:
                existing.setdefault("api_doc_id", existing.get(spec.doc_id, ""))
            existing[spec.doc_id] = official[spec.doc_id]
            existing["official_revision_date"] = official["official_revision_date"]
            continue
        revisions.append(official)
        by_key[revision_key(official[spec.text])] = official
        added += 1
    revisions.sort(
        key=lambda revision: (
            revision is current,
            revision.get("official_revision_date", ""),
            revision["first_observed_at"],
        ),
        reverse=True,
    )
    if not revisions and spec is not EE:
        del item[spec.revisions]
    item[spec.fetched_at] = observed_at or now_utc()
    if current is not None:
        item[spec.history_revision] = _history_revision(current, spec)
    atomic_json(path, item)
    return added


def history_pending(item_seq: str, items_dir: Path, spec: DocSpec = EE) -> bool:
    try:
        item = json.loads((items_dir / f"{item_seq}.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return True
    revisions = item.get(spec.revisions) or []
    if spec is not EE and not revisions:
        return False
    fetched_at = str(item.get(spec.fetched_at) or "").strip()
    if not fetched_at or not revisions:
        return not fetched_at
    current = revisions[0]
    if spec.history_revision in item:
        return item[spec.history_revision] != _history_revision(current, spec)
    first_observed_at = current["first_observed_at"]
    return first_observed_at > fetched_at or (
        current["last_observed_at"] >= fetched_at
        and any(first_observed_at <= revision["first_observed_at"] <= fetched_at for revision in revisions[1:])
    )


SYNC_PATH = DATA / "mfds" / "sync.json"
BACKFILL_PATH = DATA / "mfds" / "backfill.json"


def load_sync() -> dict | None:
    """마지막 변경분 동기화 상태를 읽는다. 없거나 손상되었으면 None.

    구버전 파일의 `seen_heads` 필드는 조용히 무시한다(검색어 sweep이 사라지면서 더 이상 쓰이지 않는다).
    """
    try:
        sync = json.loads(SYNC_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(sync, dict) or not str(sync.get("last_change_date") or "").strip():
        return None
    return sync


def save_sync(last_change_date: str, last_full_run: str | None) -> None:
    """동기화 상태를 쓴다. `last_full_run`은 마지막 전량 열거(--full) 시각(UTC ISO)이다 —
    평일 증분만으로는 CHANGE_DATE가 빈 6,205건을 영원히 놓치므로, 이 값으로 전량 이후 경과시간을
    판단한다.
    """
    atomic_json(SYNC_PATH, {
        "last_change_date": last_change_date,
        "last_full_run": last_full_run,
    })


def load_backfill(start_date: str) -> dict | None:
    """같은 시작일로 중단된 백필이 있으면 다음 미완료 구간을 돌려준다."""
    try:
        state = json.loads(BACKFILL_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if (
        isinstance(state, dict)
        and state.get("start_date") == start_date
        and DATE_YYYYMMDD.fullmatch(str(state.get("next_date") or ""))
        and DATE_YYYYMMDD.fullmatch(str(state.get("end_date") or ""))
    ):
        return state
    return None


def save_backfill(start_date: str, next_date: str, end_date: str) -> None:
    atomic_json(BACKFILL_PATH, {
        "start_date": start_date,
        "next_date": next_date,
        "end_date": end_date,
    })


def month_window(start_date: str, end_date: str) -> tuple[str, str]:
    """start_date가 속한 달의 말일까지, 단 전체 종료일을 넘지 않는 구간."""
    start = datetime.strptime(start_date, "%Y%m%d").date()
    first_next_month = (
        start.replace(year=start.year + 1, month=1, day=1)
        if start.month == 12 else start.replace(month=start.month + 1, day=1)
    )
    window_end = min(first_next_month - timedelta(days=1),
                     datetime.strptime(end_date, "%Y%m%d").date())
    return start.strftime("%Y%m%d"), window_end.strftime("%Y%m%d")


def next_date(value: str) -> str:
    return (datetime.strptime(value, "%Y%m%d").date() + timedelta(days=1)).strftime("%Y%m%d")


def _print_summary(stats: dict) -> None:
    print(
        f"[MFDS] 수집 항목={stats['fetched']}건, 신규 개정={stats['new']}건, "
        f"과거 허가이력={stats['history']}건, 변동 없음={stats['unchanged']}건, "
        f"이력 미수집={stats['history_skipped']}건, 용법·용량 신규·변경={stats['usage_new']}건, "
        f"용법·용량 과거 이력={stats['usage_history']}건"
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="공공데이터포털 의약품 제품 허가정보 수집")
    parser.add_argument("--max-items", type=int, default=None, help="저장 항목 상한(기본: 제한 없음)")
    parser.add_argument("--page-size", type=int, default=DEFAULT_PAGE_SIZE, help="페이지당 건수")
    parser.add_argument("--incremental-workers", type=int, default=DEFAULT_INCREMENTAL_WORKERS,
                        help="변경분 품목 병렬 처리 수(기본: 8)")
    parser.add_argument("--changes-since",
                        help="지정일(YYYYMMDD)부터 변경분을 다시 조회해 과거 누락을 복구")
    parser.add_argument("--skip-history", action="store_true", help="의약품안전나라 효능·효과 및 용법·용량 변경이력 수집 생략")
    parser.add_argument("--history-backfill-limit", type=int, default=DEFAULT_HISTORY_BACKFILL_LIMIT,
                        help="변경분 처리 뒤 이력이 없는 기존 품목을 이만큼 추가 백필(기본: 200)")
    parser.add_argument("--usage-history-backfill-limit", type=int, default=DEFAULT_USAGE_HISTORY_BACKFILL_LIMIT,
                        help="이력이 없는 품목의 용법·용량 변경이력을 실행당 이만큼 백필(기본: 200)")
    parser.add_argument("--full", action="store_true",
                        help="변경분 대신 전량 열거로 수집(최초 구축·주간 재구축용)")
    args = parser.parse_args(argv)
    for name in ("max-items", "page-size", "incremental-workers", "history-backfill-limit",
                 "usage-history-backfill-limit"):
        value = getattr(args, name.replace("-", "_"))
        if value is not None and value < 1:
            parser.error(f"--{name}은(는) 1 이상이어야 합니다")
    if args.changes_since:
        try:
            parse_changes_since(args.changes_since)
        except ValueError as exc:
            parser.error(str(exc))
    if args.full and args.changes_since:
        parser.error("--full과 --changes-since는 함께 사용할 수 없습니다")
    if args.max_items and args.changes_since:
        parser.error("--max-items와 --changes-since는 함께 사용할 수 없습니다")

    service_key = os.environ.get("DATA_GO_KEY")
    if not service_key:
        print("DATA_GO_KEY 환경 변수가 설정되지 않아 의약품 허가정보 수집을 건너뜁니다.")
        return 0
    service_key = urllib.parse.unquote(service_key)

    stats = {"fetched": 0, "new": 0, "history": 0, "unchanged": 0,
             "history_skipped": 0, "usage_new": 0, "usage_history": 0}
    cautions = None
    history_state = {"enabled": not args.skip_history, "failures": 0}
    seen: set[str] = set()
    state_lock = Lock()

    def budget_left() -> int | None:
        return None if args.max_items is None else args.max_items - stats["fetched"]

    def budget_exhausted() -> bool:
        left = budget_left()
        return left is not None and left <= 0

    def collect_history(seq: str, observed_at: str, spec: DocSpec = EE) -> None:
        """허가이력 1건을 받아 병합한다.

        실패는 품목 단위로 넘긴다. history_fetched_at 마커가 남지 않으므로 해당 품목은
        다음 실행의 백필 대상이 되고, 연속 실패가 이어지면 이번 실행의 이력 수집만
        중단해 품목 수집을 지킨다.
        """
        try:
            history_count = merge_history(seq, fetch_history(seq, observed_at, spec), ITEMS_DIR, observed_at, spec)
            with state_lock:
                stats["history" if spec is EE else "usage_history"] += history_count
                history_state["failures"] = 0
        except RuntimeError as exc:
            with state_lock:
                history_state["failures"] += 1
                stats["history_skipped"] += 1
                stop_history = history_state["failures"] >= HISTORY_FAILURE_LIMIT
                if stop_history:
                    history_state["enabled"] = False
            print(f"허가이력 수집 실패({seq}, {spec.doc_type}): {exc}")
            if stop_history:
                print("연속 실패로 이번 실행의 허가이력 수집을 중단합니다. "
                      "미수집 품목은 다음 실행에서 백필합니다.")

    def process_row(row: dict) -> None:
        seq = str(row.get("ITEM_SEQ") or "").strip()
        with state_lock:
            if not seq or seq in seen:
                return
            seen.add(seq)
        observed_at = now_utc()
        statuses = merge_item_docs(row, ITEMS_DIR, observed_at)
        result = statuses["EE"]
        with state_lock:
            stats["fetched"] += 1
            stats["unchanged" if result == "unchanged" else "new"] += 1
            stats["usage_new"] += statuses["UD"] in ("new", "changed")
            history_enabled = history_state["enabled"]
        if cautions is not None:
            cautions.write(json.dumps({
                "item_seq": seq, "text": normalize_ee(row.get("NB_DOC_DATA")),
                "doc_id": str(row.get("NB_DOC_ID") or "").strip(), "observed_at": observed_at,
            }, ensure_ascii=False) + "\n")
        if history_enabled and (result != "unchanged" or history_pending(seq, ITEMS_DIR)):
            collect_history(seq, observed_at)
        if history_state["enabled"] and statuses["UD"] == "changed":
            collect_history(seq, observed_at, UD)

    def backfill_pending_history(limit: int, spec: DocSpec = EE) -> None:
        for path in sorted(ITEMS_DIR.glob("*.json")):
            if limit <= 0 or not history_state["enabled"]:
                return
            seq = path.stem
            if (spec is EE and seq in seen) or not history_pending(seq, ITEMS_DIR, spec):
                continue
            limit -= 1
            collect_history(seq, now_utc(), spec)

    sync = load_sync()
    has_items = ITEMS_DIR.is_dir() and any(ITEMS_DIR.glob("*.json"))
    end_date = today_kst()
    previous_full_run = str((sync or {}).get("last_full_run") or "") or None

    def finish(save_state, *, full_sweep: bool = False):
        if budget_exhausted():
            print("--max-items 상한에 도달해 동기화 상태를 갱신하지 않습니다. 다음 실행이 같은 범위를 다시 처리합니다.")
        else:
            save_state()
        if full_sweep:
            backfill_start = perf_counter()
        if history_state["enabled"] and args.history_backfill_limit:
            backfill_pending_history(args.history_backfill_limit)
        if history_state["enabled"] and args.usage_history_backfill_limit:
            backfill_pending_history(args.usage_history_backfill_limit, UD)
        if full_sweep:
            print(f"이력 백필 소요 시간 {perf_counter() - backfill_start:.2f}초")
        _print_summary(stats)
        return 0

    if args.full or (not args.changes_since and (sync is None or not has_items)):
        enumeration_start = perf_counter()
        try:
            universe = collect_universe(service_key)
            if not universe:
                raise RuntimeError("MFDS 전량 열거 결과가 비어 있습니다")
        except RuntimeError as exc:
            print(f"전량 열거 실패: {exc}")
            return 1
        print(f"전량 열거 소요 시간 {perf_counter() - enumeration_start:.2f}초")
        processing_start = perf_counter()
        CAUTIONS_PATH.parent.mkdir(parents=True, exist_ok=True)
        partial = None
        try:
            with tempfile.NamedTemporaryFile(
                "w", encoding="utf-8", dir=CAUTIONS_PATH.parent, suffix=".tmp", delete=False,
            ) as cautions:
                partial = Path(cautions.name)
                for row in universe:
                    if budget_exhausted():
                        break
                    process_row(row)
            if stats["fetched"] == len(universe):
                os.replace(partial, CAUTIONS_PATH)
        finally:
            if partial is not None:
                partial.unlink(missing_ok=True)
        print(f"품목 처리 소요 시간 {perf_counter() - processing_start:.2f}초")
        return finish(lambda: save_sync(end_date, now_utc()), full_sweep=True)

    def process_changed_range(start_date: str, range_end: str) -> bool:
        try:
            changed = collect_changed(
                service_key, start_date, range_end, args.page_size,
            )
        except RuntimeError as exc:
            print(f"변경분 조회 실패({start_date}~{range_end}): {exc}")
            return False
        eligible = []
        for row in changed:
            seq = str(row.get("ITEM_SEQ") or "").strip()
            if not seq:
                continue
            eligible.append(row)
            left = budget_left()
            if left is not None and len(eligible) >= left:
                break
        with ThreadPoolExecutor(max_workers=args.incremental_workers) as executor:
            list(executor.map(process_row, eligible))
        return True

    if args.changes_since:
        checkpoint = load_backfill(args.changes_since)
        backfill_end = str(checkpoint["end_date"]) if checkpoint else end_date
        cursor = str(checkpoint["next_date"]) if checkpoint else args.changes_since
        if not checkpoint:
            save_backfill(args.changes_since, cursor, backfill_end)
        while cursor <= backfill_end:
            range_start, range_end = month_window(cursor, backfill_end)
            if not process_changed_range(range_start, range_end):
                _print_summary(stats)
                return 1
            cursor = next_date(range_end)
            save_backfill(args.changes_since, cursor, backfill_end)
        BACKFILL_PATH.unlink(missing_ok=True)
        previous_sync_date = str((sync or {}).get("last_change_date") or "")
        return finish(lambda: save_sync(max(previous_sync_date, backfill_end), previous_full_run))

    if not process_changed_range(str((sync or {})["last_change_date"]), end_date):
        _print_summary(stats)
        return 1
    return finish(lambda: save_sync(end_date, previous_full_run))


if __name__ == "__main__":
    raise SystemExit(main())
