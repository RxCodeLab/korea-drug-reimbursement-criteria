import re
import unicodedata
from collections.abc import Iterable
from dataclasses import dataclass

ACTION_LABELS = {
    "notice": "고시문",
    "comparison": "변경대비표",
    "reason": "개정이유",
    "qa": "질의응답",
    "transition": "경과규정",
    "other": "기타자료",
    "annex": "별지",
    "": "기준",
}

ROLE_ORDER = ("notice", "reason", "comparison", "annex", "transition", "qa", "other")

CRITERIA_SCHEMA_VERSION = 1
KOREAN_MARKERS = "가나다라마바사아자차카타파하"
MAX_BODY_CHARS = 50_000

MFDS_SCHEMA_VERSION = 1

FTS_TABLE_SQL = (
    "CREATE VIRTUAL TABLE fts USING fts5(title, body, content='search_entries', "
    "content_rowid='id', tokenize='unicode61 remove_diacritics 2')"
)

RE_PUMMYEONG = re.compile(r"\(품명\s*:")
# Starts another annex (e.g. the TB pre-review procedure after the last criterion). Ends the current criterion.
RE_ANNEX_START = re.compile(r"^\[별지\s*\d*\]$")

CLASS_HEADER = re.compile(r"^\[[^\]]*\]\s*")
PUMMYEONG = re.compile(r"\(\s*품명\s*[:∶]?\s*([^)]*)\)")
ATTACHMENT_NAME = re.compile(r"\.(hwpx?|pdf|docx?|xlsx?|zip|txt)$", re.IGNORECASE)
WHITESPACE = re.compile(r"\s+")
LATIN = re.compile(r"[A-Za-z0-9]")
FORM_SUFFIX = re.compile(
    r"\s+(?:경구제|주사제|외용제|흡입제|점안제|비강분무제|좌제|연고제|액제|패취제|서방형제제)$"
)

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

def mfds_history_revision(revision: dict, spec: DocSpec) -> list[str]:
    return [revision.get("content_sha256", ""), revision.get("api_doc_id", revision.get(spec.doc_id, ""))]


def mfds_history_complete(item: dict, spec: DocSpec) -> bool:
    revisions = item.get(spec.revisions) or []
    return bool(revisions and item.get(spec.fetched_at)
                and item.get(spec.fetched_at + "_verified") is True
                and item.get(spec.history_revision) == mfds_history_revision(revisions[0], spec))


def norm_title(class_no: str, title: str) -> str:
    """Item identity: the title before (품명, lowercased without spaces or middle dots.

    NFKC folds compatibility characters (Ⅷ→VIII, ㎍→μg) so spelling variants across notices stay one history.
    """
    head = re.split(r"\(품명", title)[0]
    return f"[{class_no}]" + re.sub(r"[\s·ㆍ]+", "", unicodedata.normalize("NFKC", head)).lower()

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
