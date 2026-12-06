import json
import os
import re
import time
import urllib.parse

from drug_criteria.contracts.criteria_constants import DOC_SPECS, EE, DocSpec
from drug_criteria.infra.common import http_get, redact_text
from drug_criteria.parsing.mfds_text import normalize_ee
from drug_criteria.sources.mfds.history_html import parse_history
from drug_criteria.sources.mfds.merge import scalar_fields


API_URL = "https://apis.data.go.kr/1471000/DrugPrdtPrmsnInfoService07/getDrugPrdtPrmsnDtlInq06"
HISTORY_URL = "https://nedrug.mfds.go.kr/pbp/CCBBB01/getItemChangeHistList"
DEFAULT_PAGE_SIZE = 100
REQUEST_SLEEP = 0.0
RESULT_OK = "00"
UNIVERSE_PAGE_SIZE = 500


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
        if page_no == 1 or page_no % 10 == 0:
            print(f"식약처 전량 조회 {page_no}쪽, 전체 {total}건", flush=True)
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
