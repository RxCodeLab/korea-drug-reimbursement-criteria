import re
from datetime import date
from html.parser import HTMLParser

from drug_criteria.contracts.criteria_constants import EE, DocSpec
from drug_criteria.parsing.mfds_text import NORMALIZER_VERSION, content_sha256, normalize_ee


DETAIL_URL = "https://nedrug.mfds.go.kr/pbp/CCBBB01/getItemDetail"
HISTORY_TABLE_ID = "hist_list"
HISTORY_ONCLICK = re.compile(r"detailHist\(\s*'([^']+)'\s*,\s*'(\d{4}-\d{2}-\d{2})'")


class _HistoryTableParser(HTMLParser):
    """의약품안전나라 변경이력 페이지의 `<table id="hist_list">` 안 개정 링크를 읽는다.

    표 자체가 없으면 차단·점검 페이지거나 마크업이 바뀜 것이므로 호출자가 실패로 처리한다.
    """

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.table_found = False
        self.table_closed = False
        self.invalid_entry = False
        self.empty_result = False
        self._cell = None
        self._depth = 0
        self.entries: list[tuple[str, str, str]] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attributes = dict(attrs)
        if tag == "table":
            if attributes.get("id") == HISTORY_TABLE_ID:
                self.invalid_entry |= self.table_found
                self.table_found = True
                self._depth = 1
            elif self._depth:
                self._depth += 1
            return
        if tag == "td" and self._depth == 1:
            self._cell = []
        if tag == "a" and self._depth == 1:
            document = attributes.get("data-docdata")
            onclick = HISTORY_ONCLICK.search(attributes.get("onclick") or "")
            if document is not None and onclick:
                self.entries.append((document, onclick.group(1), onclick.group(2)))
            elif document is not None or "detailHist" in (attributes.get("onclick") or ""):
                self.invalid_entry = True

    def handle_endtag(self, tag: str) -> None:
        if tag == "td" and self._cell is not None:
            self.empty_result |= " ".join("".join(self._cell).split()) == "조회 결과가 없습니다."
            self._cell = None
        if tag == "table" and self._depth:
            self._depth -= 1
            if self._depth == 0:
                self.table_closed = True

    def handle_data(self, data: str) -> None:
        if self._cell is not None:
            self._cell.append(data)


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
    if not parser.table_closed or parser.invalid_entry or bool(parser.entries) == parser.empty_result:
        raise RuntimeError(f"MFDS 변경이력 표의 응답이 불완전합니다 (품목 {item_seq})")
    revisions: list[dict] = []
    seen: set[str] = set()
    for document, official_id, official_date in parser.entries:
        try:
            date.fromisoformat(official_date)
        except ValueError:
            raise RuntimeError(f"MFDS 변경이력 표의 개정일이 올바르지 않습니다 (품목 {item_seq})") from None
        text = normalize_ee(document)
        if not text or not official_id.strip():
            raise RuntimeError(f"MFDS 변경이력 표의 본문 또는 문서 ID가 없습니다 (품목 {item_seq})")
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
