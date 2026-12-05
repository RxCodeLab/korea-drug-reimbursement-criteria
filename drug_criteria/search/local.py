import argparse
import hashlib
import html
import json
import re
import sqlite3
import sys
import unicodedata
import urllib.parse
import webbrowser
from contextlib import closing
from pathlib import Path

from drug_criteria.contracts.paths import BASE, DATA, DB_PATH
from drug_criteria.storage.fingerprints import file_sha256, matches_ingest_run
from drug_criteria.contracts.criteria_constants import ACTION_LABELS, MAX_BODY_CHARS, ROLE_ORDER
from drug_criteria.contracts.site_series import (
    attachment_label, book_page_label, notice_heading, series_evidence, series_revision_date,
)

_SEARCH_WHITESPACE = re.compile(r"[\t\n\v\f\r \u00a0\u1680\u2000-\u200a\u2028\u2029\u202f\u205f\u3000\ufeff]+")
_CLASS_NUMBER = re.compile(r"^\[[0-9]+\] *")
_PARAGRAPH_NUMBER = r"(?:[（(]?[0-9]{1,2}[.)．）]|[①-⑳]) *"
_SUBSECTION_NUMBER = r"[가나다라마바사아자차카타파하][.)．）] *"
_SCOPE_HEADING = re.compile(
    r"^(?:" + _PARAGRAPH_NUMBER + r")?(?:약(?:효분류|제)의? +(?:적용 +)?범위|적용 +범위)"
    r"(?=$|[ :：.．○●◦•·–—-])[ :：.．]*"
)
_SCOPE_OPENING = re.compile(r"^(?:[○●◦•·–—-] *)*가[.)．）] *(?:항암요법제 사용 관련 *)?")
_SCOPE_END = re.compile(r" +(?:(?:" + _PARAGRAPH_NUMBER + r")(?=[가-힣])|" + _SUBSECTION_NUMBER + r")")
_SCOPE_BULLET = re.compile(r"[○●◦•]")
_SCOPE_CLASS = re.compile(r"(?:^|[ ,，;；/、.．])\[?([0-9]{3})\]? *(?=[가-힣])")
_SCOPE_NAME_END = re.compile(r"[(（,，;；/、.．:：]")
_SCOPE_PARENTHESES = re.compile(r"[（(][0-9]{1,2}[)）]|[()（）]")
_SCOPE_STATEMENT = re.compile(
    r"^(?:" + _PARAGRAPH_NUMBER + r")?[^.!?:：]*?환자에게[,， ]*투여하는 +"
    r"([가-힣]+(?: [가-힣]+)*?제)(?:은|는)[ ,，:：]*허가사항 범위"
)

PUBLIC = BASE / "public"

_ROLE_RANK = {role: rank for rank, role in enumerate(ROLE_ORDER)}
_TRUNCATED = "\n\n[검색 색인에는 본문 일부만 표시됩니다. 전체 내용은 DB에서 확인하세요.]"

SITE_URL = "https://rxcodelab.github.io/korea-drug-reimbursement-criteria/"
FOOTER_URL = "https://github.com/RxCodeLab/korea-drug-reimbursement-criteria"
def footer_html(latest: tuple[str, str] | None = None) -> str:
    """보고서 푸터. latest=(발령일자, 발령번호)가 있으면 최근 갱신 문구를 붙인다."""
    updated = ""
    if latest and latest[0]:
        date = f"{latest[0][:4]}-{latest[0][4:6]}-{latest[0][6:8]}"
        updated = f"최근 갱신: {date} · "
    return f'<footer>{updated}<a href="{FOOTER_URL}">데이터 수집·검증 과정 보기</a></footer>'


def notice_url(sequence: str) -> str:
    """국가법령정보센터의 행정규칙 상세(원문) 공개 링크."""
    return f"https://www.law.go.kr/LSW/admRulLsInfoP.do?admRulSeq={urllib.parse.quote(str(sequence))}"


def latest_notice() -> tuple[str, str] | None:
    """DB에 수록된 가장 최근 발령 고시의 (발령일자, 발령번호)."""
    try:
        with closing(sqlite3.connect(f"{DB_PATH.as_uri()}?mode=ro", uri=True)) as con:
            row = con.execute(
                "SELECT 발령일자, 발령번호 FROM versions ORDER BY 발령일자 DESC, 일련번호 DESC LIMIT 1"
            ).fetchone()
    except sqlite3.DatabaseError:
        return None
    return (row[0], row[1]) if row else None


def action_label(action: str) -> str:
    return ACTION_LABELS.get(action, action)


def role_rank(role: str) -> int:
    return _ROLE_RANK.get(role, len(ROLE_ORDER))


def date_label(effective_date: str) -> str:
    return f"{effective_date[:4]}-{effective_date[4:6]}-{effective_date[6:8]}" if effective_date else ""


def revision_date(record: dict) -> str:
    return series_revision_date(record, date_label)


def revision_header(effective_date: str, notice_number: str) -> str:
    return f"{date_label(effective_date)} 시행 · 고시 제{notice_number}호"


def sort_newest_first(records: list[dict]) -> list[dict]:
    return sorted(records, key=lambda record: (record["effective_date"], record["sequence"]), reverse=True)


def _without_scope_parentheses(text: str) -> str:
    parts = []
    depth = 0
    start = 0
    for token in _SCOPE_PARENTHESES.finditer(text):
        if token[0] in ("(", "（"):
            if depth == 0:
                parts.extend((text[start:token.start()], ","))
            depth += 1
        elif token[0] in (")", "）") and depth:
            depth -= 1
            start = token.end()
    if depth == 0:
        parts.append(text[start:])
    return "".join(parts)


def _scope_class_names(section: str) -> list[str]:
    section = _SCOPE_OPENING.sub("", section, count=1)
    section = _SCOPE_END.split(_without_scope_parentheses(section), maxsplit=1)[0]
    names = []
    for part in _SCOPE_BULLET.split(section.lstrip("○●◦• ")):
        part = part.strip()
        entries = list(_SCOPE_CLASS.finditer(part))
        if not entries or entries[0].start() != 0:
            break
        ends = [entry.start() for entry in entries[1:]] + [len(part)]
        for entry, end in zip(entries, ends, strict=True):
            name = _SCOPE_NAME_END.split(part[entry.end():end], maxsplit=1)[0].strip()
            if name:
                names.append(name)
    return names


def criterion_rank(record: dict, phrase: str) -> int:
    if any(phrase in normalize_search_text(field or "") for field in (record["title"], record.get("aliases"))):
        return 3
    class_name = _CLASS_NUMBER.sub("", normalize_search_text(record.get("class_header") or ""))
    if phrase in class_name:
        return 2
    if class_name.startswith("[일반원칙]"):
        text = normalize_search_text(record.get("body") or "")
        heading = _SCOPE_HEADING.match(text)
        if heading:
            return 2 if any(phrase in name for name in _scope_class_names(text[heading.end():])) else 0
        statement = _SCOPE_STATEMENT.match(text)
        if statement and phrase in statement[1]:
            return 1
    return 0


def group_criteria(records: list[dict], phrase: str = "") -> list[list[dict]]:
    groups: dict[str, list[dict]] = {}
    for record in records:
        groups.setdefault(record["key"], []).append(record)
    ordered = [sort_newest_first(items) for items in groups.values()]
    ordered.sort(key=lambda items: (
        max(criterion_rank(record, phrase) for record in items) if phrase else 0,
        items[0]["effective_date"],
        items[0]["sequence"],
    ), reverse=True)
    return ordered


def group_documents(records: list[dict]) -> list[list[dict]]:
    """문서 레코드를 행정규칙 일련번호(개정 회차)별로 묶어 개정은 최신 순으로, 그 안에서는 역할 순위·첨부 순번으로 정렬한다."""
    groups: dict[str, list[dict]] = {}
    for record in records:
        groups.setdefault(record["sequence"], []).append(record)
    ordered = [sorted(items, key=lambda record: (role_rank(record["role"]), record["ordinal"])) for items in groups.values()]
    ordered.sort(key=lambda items: (items[0]["effective_date"], items[0]["sequence"]), reverse=True)
    return ordered


def normalize_search_text(text: str) -> str:
    return _SEARCH_WHITESPACE.sub(" ", text.lower()).strip(" ")


def search_phrase(terms: list[str]) -> str:
    phrase = normalize_search_text(" ".join(terms))
    return phrase if any(unicodedata.category(char)[0] in "LN" for char in phrase) else ""


def matches(record: dict, phrase: str) -> bool:
    fields = (
        record["title"], record["body"], record.get("class_header", ""), date_label(record["effective_date"]),
        record["effective_date"], notice_heading(record), record.get("aliases", ""), record.get("series_label", ""),
        record.get("baseline_date", ""), date_label(record.get("baseline_date", "")),
    )
    return any(phrase in normalize_search_text(field or "") for field in fields)


def indexes_match_database(database_hash: str, index_hashes: dict[str, str]) -> bool:
    try:
        build = json.loads(DB_PATH.with_name("site-build.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    return build == {"db_sha256": database_hash, "index_sha256": index_hashes}


def read_published_indexes(public: Path | None = None) -> tuple[list[dict], dict[str, str]] | None:
    public = PUBLIC if public is None else public
    try:
        directory = public.stat()
        records = []
        hashes = {}
        for filename, is_document in (
            ("search-index.json", False),
            ("documents-index.json", True),
        ):
            contents = (public / filename).read_bytes()
            rows = json.loads(contents.decode("utf-8"))
            text_fields = ("role",) if is_document else ("key", "action")
            required = ("title", "body", "effective_date", "notice_number", "sequence", *text_fields)
            if not isinstance(rows, list) or any(
                not isinstance(row, dict)
                or any(not isinstance(row.get(key), str) for key in required)
                or any(row.get(key) is not None and not isinstance(row[key], str)
                       for key in ("class_header", "aliases", "hira_url", "source_name"))
                or (is_document and (row["role"] not in _ROLE_RANK or type(row.get("ordinal")) is not int))
                or (not is_document and row.get("role", "") != "")
                for row in rows
            ):
                return None
            records.extend(rows)
            hashes[filename] = hashlib.sha256(contents).hexdigest()
        current_directory = public.stat()
        if (directory.st_dev, directory.st_ino) != (current_directory.st_dev, current_directory.st_ino):
            return None
        return records, hashes
    except (OSError, ValueError):
        return None


def read_database() -> list[dict]:
    try:
        DB_PATH.stat()
        with closing(sqlite3.connect(f"{DB_PATH.as_uri()}?mode=ro", uri=True)) as con:
            con.row_factory = sqlite3.Row
            has_sources = con.execute(
                "SELECT 1 FROM sqlite_schema WHERE type = 'table' AND name = 'qa_sources'"
            ).fetchone()
            provenance_columns = ", q.source_page, q.attribution, q.source_ordinal AS qa_source_ordinal" if has_sources else ""
            provenance_join = "LEFT JOIN qa_sources q ON q.attachment_id = a.attachment_id" if has_sources else ""
            rows = con.execute(f"""
                SELECT e.*, v.효력일, v.발령번호, v.일련번호,
                       a.original_name AS source_name, a.sha256 AS source_sha256,
                       a.role AS source_role, a.ordinal AS source_ordinal{provenance_columns}
                FROM entries e
                JOIN versions v ON v.ver_id = e.ver_id
                JOIN attachments a ON a.attachment_id = e.attachment_id
                {provenance_join}
                ORDER BY e.block_identity, v.효력일, v.일련번호, a.sha256, e.id
            """)
            return [record_from_row(row) for row in rows]
    except FileNotFoundError as exc:
        raise RuntimeError(f"검색 DB가 없습니다: {DB_PATH} (`python ingest.py`를 먼저 실행하세요)") from exc
    except (OSError, sqlite3.DatabaseError, IndexError) as exc:
        raise RuntimeError("검색 DB를 읽을 수 없습니다. `python ingest.py`로 다시 생성하세요") from exc


def search_records() -> tuple[str, list[dict]]:
    published = read_published_indexes()
    if published is None:
        return "SQLite 검색 DB", read_database()
    records, index_hashes = published
    try:
        try:
            database_hash = file_sha256(DB_PATH)
        except FileNotFoundError:
            return "게시 색인", records
        if indexes_match_database(database_hash, index_hashes):
            with closing(sqlite3.connect(f"{DB_PATH.as_uri()}?mode=ro", uri=True)) as con:
                con.execute("SELECT 1 FROM versions LIMIT 1").fetchone()
            return "게시 색인", records
        database_records = read_database()
    except (OSError, sqlite3.DatabaseError, RuntimeError):
        print("경고: 검색 DB를 읽을 수 없어 게시 색인을 사용합니다.", file=sys.stderr)
        return "게시 색인", records
    remedy = (
        "`python build_site.py`를 실행하세요."
        if matches_ingest_run(DB_PATH, DB_PATH.parent / "normalized", database_hash)
        else "`python ingest.py` 실행 후 `python build_site.py`를 실행하세요."
    )
    print(
        "경고: 게시 색인과 검색 DB의 일치를 확인할 수 없어 제품명 별칭과 추가 기준 이력을 검색에 포함하지 않습니다. "
        + remedy,
        file=sys.stderr,
    )
    return "SQLite 검색 DB", database_records


def query(terms: list[str], records: list[dict] | None = None) -> list[dict]:
    phrase = search_phrase(terms)
    if not phrase:
        return []
    if records is None:
        _, records = search_records()
    return [record for record in records if matches(record, phrase)]


def database_body(row: sqlite3.Row) -> str:
    body = row["search_body"] if "search_body" in row.keys() else None
    return row["body"] if body is None else body


def record_from_row(row: sqlite3.Row) -> dict:
    body = database_body(row)
    truncated = bool(row["class_no"]) and len(body) > MAX_BODY_CHARS
    return {
        "key": row["block_identity"],
        "title": row["title"],
        "body": body[:MAX_BODY_CHARS] if truncated else body,
        **({"truncated": True} if truncated else {}),
        "action": row["action"],
        "class_no": row["class_no"],
        "class_header": row["class_header"],
        "effective_date": row["효력일"],
        "notice_number": row["발령번호"],
        "sequence": row["일련번호"],
        "source_name": row["source_name"],
        "source_sha256": row["source_sha256"],
        "role": "" if row["class_no"] else row["source_role"],
        "ordinal": row["source_ordinal"],
        **({"source_page": row["source_page"], "attribution": row["attribution"],
            "source_ordinal": row["qa_source_ordinal"]}
           if "source_page" in row.keys() and row["source_page"] else {}),
    }


def highlight(text: str, terms: list[str]) -> str:
    out = html.escape(text)
    for t in terms:
        out = re.sub(f"({re.escape(html.escape(t))})", r"<mark>\1</mark>", out, flags=re.I)
    return out


def restore_truncated_bodies(records: list[dict]) -> list[dict]:
    if not any(record.get("truncated") for record in records):
        return records
    restored = records.copy()
    try:
        with closing(sqlite3.connect(f"{DB_PATH.as_uri()}?mode=ro", uri=True)) as con:
            con.row_factory = sqlite3.Row
            for index, record in enumerate(records):
                if not record.get("truncated"):
                    continue
                rows = con.execute("""
                    SELECT e.*
                    FROM entries e JOIN versions v USING (ver_id) JOIN attachments a USING (attachment_id)
                    WHERE v.일련번호 = :sequence AND e.title = :title AND (
                        (e.class_no = '' AND a.role = :role AND a.ordinal = :ordinal) OR
                        (e.class_no != '' AND e.block_identity = :key AND e.action = :action
                         AND a.original_name = :source_name)
                    )
                """, {field: record.get(field) for field in
                      ("sequence", "title", "role", "ordinal", "key", "action", "source_name")})
                prefix = record["body"]
                bodies = {body for row in rows if len(body := database_body(row)) > len(prefix) and body.startswith(prefix)}
                if len(bodies) == 1:
                    restored[index] = {**record, "body": bodies.pop(), "truncated": False}
    except sqlite3.DatabaseError:
        pass
    return restored


def report_body(record: dict, terms: list[str]) -> str:
    return highlight(record["body"], terms) + (_TRUNCATED if record.get("truncated") else "")


def build_html_report(terms: list[str], records: list[dict],
                      latest: tuple[str, str] | None = None) -> str:
    records = restore_truncated_bodies(records)
    criteria = [record for record in records if not record.get("role")]
    documents = [record for record in records if record.get("role")]
    parts = [f"""<!doctype html><meta charset="utf-8">
<title>급여기준 이력: {html.escape(' '.join(terms))}</title>
<style>
 body{{font-family:'Malgun Gothic',sans-serif;max-width:960px;margin:2em auto;line-height:1.6}}
 details{{border:1px solid #ccc;border-radius:6px;margin:.4em 0;padding:.3em .8em}}
 summary{{cursor:pointer;font-weight:600}}
 .ver{{color:#06c;font-weight:700}} .act{{color:#c30}}
 pre{{white-space:pre-wrap;background:#fafafa;padding:1em;border-radius:6px}}
 h2{{border-bottom:2px solid #333;padding-bottom:.2em}}
 .revision{{font-weight:700;margin:1em 0 .2em}}
 mark{{background:#ffe58f}}
 footer{{margin-top:2em;border-top:1px solid #ccc;padding-top:.6em;color:#555}}
 .live{{background:#f0f4fa;border:1px solid #ccd2dc;border-radius:6px;padding:.6em .8em;margin:1em 0}}
 .live input{{padding:.45em;font-size:1em;border:1px solid #8993a4;border-radius:4px;width:min(24em,60%)}}
</style>
<h1>급여기준 이력: {html.escape(' '.join(terms))}</h1>
<div class="live"><form action="{SITE_URL}" method="get">
<input name="q" type="search" value="{html.escape(' '.join(terms))}">
<button>최신 데이터에서 검색</button></form>
<p style='margin:.4em 0 0'>이 보고서는 생성 시점의 자료입니다. <a href="{SITE_URL}?q={urllib.parse.quote(' '.join(terms))}">웹 검색 서비스에서 최신 이력 보기</a></p></div>"""]

    for items in group_criteria(criteria, search_phrase(terms)):
        newest = items[0]
        parts.append(f"<h2>{highlight(newest['title'], terms)}</h2>")
        if newest.get("class_header"):
            parts.append(f"<p><i>{html.escape(newest['class_header'])}</i></p>")
        if newest.get("series_label"):
            parts.append(f'<p>{html.escape(newest["series_label"])}</p>')
        for record in items:
            label = action_label(record["action"])
            effective = revision_date(record)
            notice = notice_heading(record)
            attribution = record.get("attribution")
            credit = ""
            if attribution:
                credit = (f'<p><a href="{html.escape(attribution["url"], quote=True)}">'
                          f'{html.escape(attribution["credit"])}</a>')
                if attribution["terms"]:
                    credit += f' · {html.escape(attribution["terms"])}'
                credit += "</p>"
            url = record.get("source_url") or record.get("hira_url") or notice_url(record["sequence"])
            heading = " · ".join(filter(None, (effective, notice, "" if record.get("book_pages") else label)))
            link_label = ("심평원 PDF 원문 보기" if record.get("book_pages")
                          else "건강보험심사평가원 원문 보기" if record.get("hira_url")
                          else "국가법령정보센터 원문 보기")
            if record.get("book_pages"):
                link_label = f"{book_page_label(record)} · {link_label}"
            link = f"<p><a href='{html.escape(url, quote=True)}' target='_blank' rel='noopener'>{link_label}</a></p>"
            details = series_evidence(record, date_label)
            if record.get("attachment_name"):
                details.append(attachment_label(record))
            facts = f'<p>{html.escape(" · ".join(details))}</p>' if details else ""
            summary = f"<span class='ver'>{html.escape(heading)}</span>"
            if record.get("link_only"):
                parts.append(f"<p>{summary}</p>{link}{facts}")
            else:
                parts.append(f"<details><summary>{summary}</summary>{link}{facts}{credit}"
                             f"<pre>{report_body(record, terms)}</pre></details>")


    if documents:
        parts.append(f"<h2>관련 고시문 및 첨부자료 {len(documents)}건</h2>")
        for items in group_documents(documents):
            head = items[0]
            badges = "".join(
                f"<span class='act'>{html.escape(action_label(role))}</span>"
                for role in sorted({record["role"] for record in items}, key=role_rank))
            address = (head.get("source_page") if head["sequence"].startswith("mohw-") else None)
            address = html.escape(address or notice_url(head["sequence"]), quote=True)
            parts.append(
                f"<p class='revision'>{html.escape(revision_header(head['effective_date'], head['notice_number']))}"
                f" · {badges} · <a href='{address}' target='_blank' rel='noopener'>원문</a></p>")
            for record in items:
                attribution = ""
                if record.get("source_page") and record.get("attribution"):
                    source_page = html.escape(record["source_page"], quote=True)
                    credit = html.escape(record["attribution"])
                    source_ordinal = record.get("source_ordinal")
                    ordinal = f" · 첨부 {source_ordinal}번" if type(source_ordinal) is int else ""
                    attribution = f"<p>{credit} · <a href='{source_page}'>공식 게시물</a>{ordinal}</p>"
                parts.append(
                    f"<details><summary><span class='act'>{html.escape(action_label(record['role']))}</span> "
                    f"{html.escape(record.get('source_name') or record['title'])}</summary>"
                    f"{attribution}<pre>{report_body(record, terms)}</pre></details>")

    parts.append(footer_html(latest))
    return "\n".join(parts)


class SearchArgumentParser(argparse.ArgumentParser):
    def error(self, message: str) -> None:
        self.exit(2, "오류: 명령줄 인수가 올바르지 않습니다. 사용법은 `python search.py --help`로 확인하세요.\n")


class KoreanHelpFormatter(argparse.HelpFormatter):
    def add_usage(self, usage, actions, groups, prefix=None):
        super().add_usage(usage, actions, groups, "사용법: ")


def main() -> None:
    parser = SearchArgumentParser(description="급여기준 변경 이력을 검색합니다.",
                                  add_help=False, formatter_class=KoreanHelpFormatter)
    parser.add_argument_group("위치 인수").add_argument(
        "terms", metavar="검색어", nargs="*", help="검색할 기준명·성분명·제품명 또는 문구")
    options = parser.add_argument_group("선택 인수")
    options.add_argument("-h", "--help", action="help", help="도움말을 표시하고 종료")
    options.add_argument("--no-open", action="store_true", help="HTML 보고서를 브라우저에서 열지 않음")
    options.add_argument("--site", type=Path, help="검색할 로컬 게시 빌드 경로")
    args = parser.parse_args()
    terms = [_SEARCH_WHITESPACE.sub(" ", " ".join(args.terms)).strip(" ")]
    if not search_phrase(terms):
        parser.exit(2, "오류: 검색어가 필요합니다.\n")
    try:
        if args.site:
            published = read_published_indexes(args.site)
            if published is None:
                raise RuntimeError("지정한 경로의 게시 색인을 읽을 수 없습니다.")
            source, records = "게시 색인", published[0]
        else:
            source, records = search_records()
        records = query(terms, records)
    except RuntimeError as exc:
        parser.exit(2, f"오류: {exc}\n")
    criteria = [record for record in records if not record.get("role")]
    documents = [record for record in records if record.get("role")]
    criterion_groups = group_criteria(criteria, search_phrase(terms))
    document_groups = group_documents(documents)

    print(f"검색 출처: {source}")
    count_label = "수록 이력" if any(record.get("book_pages") for record in criteria) else "개정 이력"
    print(f"검색어: {terms} — 급여기준 {len(criterion_groups)}개 · {count_label} {len(criteria)}건 · 관련 문서 {len(documents)}건")
    for items in criterion_groups:
        newest = items[0]
        print(f"\n== {newest['title'][:80]}")
        if newest.get("series_label"):
            print(f"  {newest['series_label']}")
        for record in items:
            label = action_label(record["action"])
            if record.get("series"):
                facts = [revision_date(record), notice_heading(record), *series_evidence(record, date_label)]
                if record.get("book_pages"):
                    facts.extend((book_page_label(record), record["source_url"]))
                else:
                    facts.append(label)
                    if record.get("attachment_name"):
                        facts.append(attachment_label(record))
                print("  " + " · ".join(filter(None, facts)))
            else:
                print(f"  {revision_header(record['effective_date'], record['notice_number'])} · {label}")
    if documents:
        print(f"\n관련 고시문 및 첨부자료 {len(documents)}건")
        for items in document_groups:
            head = items[0]
            roles = " ".join(action_label(role) for role in sorted({record["role"] for record in items}, key=role_rank))
            print(f"\n  {revision_header(head['effective_date'], head['notice_number'])} · {roles}")
            for record in items:
                print(f"    [{action_label(record['role'])}] {record.get('source_name') or record['title']}")

    out = DATA / f"report_{re.sub(r'[^A-Za-z0-9가-힣]+', '_', '_'.join(terms))[:50]}.html"
    try:
        out.write_text(build_html_report(terms, records, latest_notice()), encoding="utf-8")
    except OSError:
        parser.exit(2, f"오류: HTML 보고서를 저장할 수 없습니다: {out}\n")
    print(f"\nHTML 보고서: {out}")
    if not args.no_open:
        try:
            webbrowser.open(out.as_uri())
        except Exception:  # noqa: BLE001
            pass


if __name__ == "__main__":
    main()
