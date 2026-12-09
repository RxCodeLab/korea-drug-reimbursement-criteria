import re
from collections import Counter, defaultdict
from datetime import timedelta
from html import escape
from urllib.parse import quote

from drug_criteria.contracts.coverage_dates import (member_state, proven_state, parse_date, revision_fragment, revision_member,
                                                    serialize_date, today_kst)
from drug_criteria.contracts.hira_products import SOURCE_CREDIT, SOURCE_PAGE
from drug_criteria.contracts.site_series import book_page_label, notice_heading, notice_member, printed_pages
from drug_criteria.search.drug_targets import TARGET_TYPES, target_path
from drug_criteria.search.names import iso_date
from drug_criteria.site.assets import ASSETS, compact_css, icon_links
from drug_criteria.site.coverage import coverage_style, date_control, date_script, state_markup
from drug_criteria.site.criterion import CURRENT_NOTE, kind_date, record_source, source_name, stale_notice
from drug_criteria.site.metadata import FOOTER_LABEL_PLACEHOLDER, json_ld, social_meta
from drug_criteria.site.urls import REPO_URL, SITE_URL


ROOT = "../../"
PREVIEW_ROWS = 20
GROUP_PREVIEW = 5
HEAD_CODES = 6
UNKNOWN = '<span class="coverage-state">해당일 확인 불가</span>'
RELATION_LABELS = {
    "succeeds": "후속 기준", "references": "참조하는 기준", "applies_mutatis_mutandis": "준용하는 기준",
}
RELATION_VERBS = {"references": "참조", "applies_mutatis_mutandis": "준용"}
CIRCLED = "①②③④⑤⑥⑦⑧⑨"
WORD_BREAK = re.compile(r"(?<=[가-힣])(?=\d)|(?<=·)(?=\S)")
CANDIDATE_LABELS = {"regimen_title": "항암요법 이름이 같은 후보", "title_match": "제목이 이어지는 기준 후보"}
NEDRUG = "https://nedrug.mfds.go.kr/pbp/CCBBB01/getItemDetail?itemSeq="
BODY_MODE = "본문 게시 가능"
EVIDENCE_LABELS = {"본문 게시 가능": "원문", "쪽 링크만": "책자", "번호·날짜·링크만": "원문 링크"}
LATER = ("시행 전", "종료", "이력 상충", "해당일 확인 불가")
COVERED = "급여"
RUNNING = (COVERED, "임의불가")
EXPORT_ONLY = "수출용"
UNKNOWN_STATE = "해당일 확인 불가"
FAQ_BOARD = "https://www.hira.or.kr/bbsDummy.do?pgmid=HIRAA030023080000"
FAQ_CLASS = "질의응답"


def link(url: str, label: str, *, external: bool = True) -> str:
    if not url:
        return escape(label)
    extra = ' target="_blank" rel="noopener"' if external else " data-coverage-link"
    return f'<a href="{escape(url)}"{extra}>{escape(label)}</a>'


def record_lookup(groups: list[list[dict]], catalog: list[dict], members: dict) -> dict[str, tuple]:
    paths = {entry["identity"]: entry["path"] for entry in catalog}
    found = {}
    for group in groups:
        for record in group:
            member = notice_member(record) if record.get("series") == "hira_onc" else revision_member(record, members)
            path = f'{ROOT}{paths[record["identity"]]}#{revision_fragment(record, member)}'
            suffix = str(record["sequence"]).rsplit(":", 1)[-1]
            keys = [suffix] if record.get("series") and re.fullmatch(r"[0-9a-f]{16}", suffix) else []
            if member and member.get("ledger_revision_id"):
                keys.append(member["ledger_revision_id"])
            for key in keys:
                found.setdefault(key, (record, member, path))
            if record is group[0]:
                found.setdefault(record["identity"], (record, member, path))
    return found


def name_markup(name: str) -> str:
    return WORD_BREAK.sub("<wbr>", escape(name))


def member_mark(member: dict | None) -> str:
    return state_markup(member) if member else UNKNOWN


def row_state(member: dict | None, day: str) -> tuple:
    return (member_state(member, day), proven_state(member, day)) if member else (UNKNOWN_STATE, None)


def criterion_row(record: dict, member: dict | None, path: str, *, newest_notices=None, titled: bool = True) -> str:
    url, label = record_source(record)
    effective = record.get("effective_date") or (member or {}).get("valid_from") or ""
    notice = notice_heading(record) or "공고 번호 없음"
    when = kind_date({**record, "effective_date": effective}) if effective else "시행일 미상"
    dated = escape(when) if titled else f'<a href="{escape(path)}" data-coverage-link>{escape(when)}</a>'
    paged = bool(record.get("book_pages"))
    source = escape(source_name(record)) if paged else link(url, f"{source_name(record)} 원문")
    meta = [source, dated, escape(notice), link(url, label) if paged else ""]
    note = CURRENT_NOTE if stale_notice(record, member, newest_notices) else ""
    title = (f'<a href="{escape(path)}" data-coverage-link>{name_markup(record["title"])}</a>' if titled else "")
    line = "meta" if titled else "meta history-line"
    return (f'<li data-target-row data-order="{escape(record["effective_date"] or "")}"'
            f'{" data-current-scope" if note else ""}>{title}'
            f'<p class="{line}">{" · ".join(part for part in meta if part)}{note} {member_mark(member)}</p></li>')


def node_key(node: dict) -> str:
    return node.get("revision_id") or node["id"]


def node_markup(node: dict, lookup: dict, open_text: bool) -> tuple[str, tuple | None]:
    identity = node["id"] if node["type"] != "regimen" else f'{node.get("series")}:{node["id"]}'
    if found := lookup.get(node_key(node)) or lookup.get(identity):
        return f'<a href="{escape(found[2])}" data-coverage-link>{escape(found[0]["title"])}</a>', found
    if node.get("title"):
        return escape(node["title"]), None
    if open_text and node.get("label"):
        return escape(node["label"]), None
    return escape(f'제{node["notice_no"]}호' if node.get("notice_no") else ""), None


def evidence_label(item: dict) -> str:
    page = ""
    if item.get("page"):
        page = (book_page_label({"book_pages": printed_pages(item["series"], item["page"])})
                if item.get("series") in ("hira_onc", "hira_guideline") else f'{item["page"]}쪽')
    if page:
        return page
    return " ".join(filter(None, (f'제{item["notice_no"]}호' if item.get("notice_no") else "",
                                  EVIDENCE_LABELS.get(item["mode"], "원문"))))


def evidence_links(record: dict) -> list[str]:
    own = record["subject"].get("notice_no")
    return list(dict.fromkeys(
        link(item["url"], ("이전 판 위치 · " if own and item.get("notice_no") and item["notice_no"] != own else "")
             + evidence_label(item))
        for item in record["evidence"] if item.get("url")))


def interval_text(interval: dict) -> str:
    start = iso_date(interval.get("start") or "")
    if interval.get("end"):
        return f'{start}~{iso_date(serialize_date(parse_date(interval["end"]) - timedelta(days=1)))}'
    return f"{start} 시행" if start else ""


def particle(markup: str, closed: str, open_: str) -> str:
    for char in reversed(re.sub(r"<[^>]*>|&[a-z]+;", "", markup)):
        if "가" <= char <= "힣":
            return closed if (ord(char) - 0xAC00) % 28 else open_
        if char.isdigit():
            return closed if char in "013678" else open_
        if char.isascii() and char.isalpha():
            return closed if char.lower() in "lmn" else open_
    return open_


def relation_row(record: dict, lookup: dict, *, candidate: bool = False) -> tuple[str, dict | None]:
    open_text = all(item["mode"] == BODY_MODE for item in record["evidence"])
    title, source = node_markup(record["subject"], lookup, open_text)
    member = source[1] if source else None
    criterion = source[0] if source else {}
    own = record["subject"].get("notice_no")
    notice = (notice_heading(criterion) if criterion else "") or (f"제{own}호" if own else "")
    effective = iso_date(criterion.get("effective_date") or "")
    other, other_source = node_markup(record["target"], lookup, open_text) if record["kind"] != "parent_of" else ("", None)
    missing = [f"「{part}」" for part, found in ((title, source), (other, other_source)) if part and not found]
    title, other = (f"「{part}」" if part else "" for part in (title, other))
    if other and record["kind"] == "succeeds":
        heading = f"{other}의 후속 기준: {title}"
    elif other and record["kind"] in RELATION_VERBS:
        heading = (f"{title}{particle(title, '이', '가')} {other}{particle(other, '을', '를')} "
                   f"{RELATION_VERBS[record['kind']]}")
    else:
        heading = f"{title} → {other}" if other else title
    if missing:
        heading += (" · 이 사이트에 없는 기준" if missing == [other] else
                    f" · {', '.join(missing)}{particle(missing[-1], '은', '는')} 이 사이트에 없음")
    kind = (f'관련 가능 · {CANDIDATE_LABELS.get(record["method"], "확정되지 않은 후보")}' if candidate
            else RELATION_LABELS[record["kind"]])
    when = f"{effective} 시행" if effective else interval_text(record["interval"])
    stated = not candidate and other and (record["kind"] in RELATION_VERBS or record["kind"] == "succeeds")
    meta = ["" if stated else escape(kind), escape(notice), escape(when), *evidence_links(record)]
    return (f'<li {"data-candidate-row" if candidate else "data-target-row"}>{heading}'
            f'<p class="meta">{" · ".join(part for part in meta if part)} {member_mark(member)}</p></li>'), member


def regimen_member(records: list[dict], checked: str) -> dict | None:
    spans = sorted((record["interval"]["start"], record["interval"]["end"]) for record in records)
    if not checked or not spans or not all(start for start, _ in spans):
        return None
    joined = all(spans[index][1] == spans[index + 1][0] for index in range(len(spans) - 1))
    if not joined:
        return None
    return {"kind": "operative", "valid_from": spans[0][0], "valid_to": spans[-1][1], "unverified_from": None,
            "proof": [{"checked_through": checked}]}


def regimen_row(records: list[dict], lookup: dict, checked: str) -> tuple[str, dict | None]:
    records = sorted(records, key=lambda record: (record["interval"]["start"] or "", record["id"]))
    newest = records[-1]
    subject = newest["subject"]
    exact = lookup.get(subject.get("revision_id") or "")
    found = exact or lookup.get(f'{subject.get("series")}:{subject["id"]}')
    open_text = all(item["mode"] == BODY_MODE for item in newest["evidence"])
    if found:
        title = f'<a href="{escape(found[2])}" data-coverage-link>{escape(found[0]["title"])}</a>'
    else:
        title = escape(subject.get("title") or (subject.get("label") or subject["id"] if open_text else "항암요법"))
    member = regimen_member(records, checked)
    steps = []
    for record in records:
        interval = record["interval"]
        span = iso_date(interval["start"] or "") + (
            "~" + iso_date(serialize_date(parse_date(interval["end"]) - timedelta(days=1))) if interval.get("end") else " 시행")
        notice = f'제{record["subject"]["notice_no"]}호 ' if record["subject"].get("notice_no") else ""
        steps.append(escape(notice + span))
    indication = subject.get("indication") or ""
    meta = ["항암요법 구성 약제", escape(indication) if indication else "", *steps, *evidence_links(newest)]
    return (f'<li data-target-row>{title}'
            f'<p class="meta">{" · ".join(part for part in meta if part)} {member_mark(member)}</p></li>'), member


def product_member(row: dict, fetched_on: str) -> dict | None:
    if not fetched_on or row["coverage"] not in (*RUNNING, "삭제"):
        return None
    if row["coverage"] == "삭제":
        return {"kind": "deletion", "valid_from": fetched_on, "valid_to": None, "unverified_from": None,
                "proof": [{"checked_through": fetched_on}]}
    return {"kind": "snapshot", "valid_from": fetched_on, "valid_to": None, "unverified_from": None,
            "proof": [{"checked_through": fetched_on}]}


def coverage_label(row: dict) -> str:
    return f'<span class="coverage-class">{escape(row["coverage"] or "급여 구분 없음")}</span>'


def product_row(row: dict, fetched_on: str) -> tuple[str, dict | None, str]:
    member = product_member(row, fetched_on)
    other = row["coverage"] not in (*RUNNING, "삭제")
    price = f'{int(row["ceiling_price"]):,}원 / {row["unit"]}' if row["ceiling_price"].isdigit() else "상한금액 없음"
    meta = [f'보험코드 {row["insurance_code"]}', row["manufacturer"], "" if other else row["coverage"], price,
            f'적용일 {iso_date(row["effective_date"])}' if row["effective_date"] else ""]
    mark = coverage_label(row) if other else member_mark(member)
    attribute = f' data-coverage-class="{escape(row["coverage"])}"' if other else ""
    return (f'<li data-target-row{attribute}>{name_markup(row["name"])}'
            f'<p class="meta">{" · ".join(escape(part) for part in meta if part)} {mark}</p></li>'), member, row["coverage"] if other else ""


def permit_member(item: dict, checked: str) -> dict | None:
    start = item.get("permit_date") or ""
    if not re.fullmatch(r"[0-9]{8}", start) or not checked:
        return None
    end = item.get("cancel_date") or None
    return {"kind": "operative", "valid_from": start, "valid_to": end,
            "unverified_from": None if end or item.get("status") in ("", "정상") else start,
            "proof": [{"checked_through": checked}]}


def permit_row(item: dict, checked: str) -> tuple[str, dict | None]:
    status = item.get("status") or ""
    ended = f'{status} {iso_date(item["cancel_date"])}' if item.get("cancel_date") else status if status != "정상" else ""
    meta = [f'품목기준코드 {item["item_seq"]}', item.get("entp_name", ""),
            f'허가일 {iso_date(item.get("permit_date") or "")}', ended]
    url = NEDRUG + quote(item["item_seq"])
    member = permit_member(item, checked)
    return (f'<li data-target-row>{name_markup(item["item_name"])}'
            f'<p class="meta">{" · ".join(escape(part) for part in meta if part)} · '
            f'{link(url, "허가 정보")} {member_mark(member)}</p></li>'), member


def faq_row(row: dict) -> tuple[str, None, str]:
    meta = [f'게시일 {iso_date(row["posted"])}', f'번호 {row["number"]}', row["department"]]
    pill = ' <span class="match-tier">본문에서 언급</span>' if row["basis"] == "body" else ""
    return (f'<li data-target-row data-coverage-class="{FAQ_CLASS}">{link(row["url"], row["title"])}{pill}'
            f'<p class="meta">{" · ".join(escape(part) for part in meta if part)}</p></li>'), None, FAQ_CLASS


def rows_list(rows: list[str]) -> str:
    if len(rows) <= PREVIEW_ROWS:
        return f'<ul class="target-rows">{"".join(rows)}</ul>'
    return (f'<ul class="target-rows">{"".join(rows[:PREVIEW_ROWS])}</ul>'
            f'<details class="target-more"><summary>{len(rows) - PREVIEW_ROWS:,}건 더 보기</summary>'
            f'<ul class="target-rows">{"".join(rows[PREVIEW_ROWS:])}</ul></details>')


def folded(summary: str, rows: list[str], *, extra: str = "") -> str:
    return (f'<details class="target-more"{extra}><summary>{escape(summary)}</summary>'
            f'<ul class="target-rows">{"".join(keep_dates(row) for row in rows)}</ul></details>')


def proven_parts(states: list[tuple]) -> dict[str, str]:
    found = {}
    for state in ("시행 중", "종료"):
        days = [proven[1] for _, proven in states if proven and proven[0] == state]
        if days:
            day = min(days)
            found[state] = f"{day[:4]}-{day[4:6]}-{day[6:]}까지 {state} 확인 {len(days)}건"
    return found


def summary_text(states: list[tuple], classes: list[str]) -> str:
    if not states and not classes:
        return "미수록"
    counts = Counter(status for status, proven in states if not proven)
    proven = proven_parts(states)
    parts = []
    if states:
        running, unknown = counts["시행 중"], counts[UNKNOWN_STATE]
        lead = (f"시행 중 {running}건" if running else proven.pop("시행 중") if "시행 중" in proven
                else UNKNOWN_STATE if unknown == len(states) else f"{UNKNOWN_STATE} {unknown}건" if unknown
                else "시행 중인 행 없음")
        parts.append(lead)
        if "시행 중" in proven:
            parts.append(proven.pop("시행 중"))
        parts += [f"{state} {counts[state]}건" for state in LATER
                  if counts[state] and not (state == UNKNOWN_STATE and lead.startswith(UNKNOWN_STATE))]
        parts += proven.values()
    parts += [f"{name} {count}건" for name, count in sorted(Counter(classes).items())]
    return " · ".join(parts)


def candidate_list(rows: list[str]) -> str:
    if not rows:
        return ""
    return (f'<details class="target-more target-candidates" data-candidates><summary>관련 가능 {len(rows):,}건</summary>'
            '<p class="meta">원문 위치는 확인했지만 관계를 확정하지 않은 후보입니다. 위 요약의 건수에 넣지 않습니다.</p>'
            f'<ul class="target-rows">{"".join(keep_dates(row) for row in rows)}</ul></details>')


DATE_TEXT = re.compile(r"(?<![\w-])((?:(?:허가일|적용일|게시일|조회일|마지막 확인|허가 취하|취소|취하) )?\d{4}-\d{2}-\d{2}"
                       r"(?: (?:시행(?: · (?:신설|변경|삭제))?|신설|변경|삭제))?)(?![\w-])")


NOTICE_TEXT = re.compile(r"(?:(?:고시|공고) )?제\d{4}-\d+호")


def unbroken(text: str) -> str:
    text = DATE_TEXT.sub(r'<span class="date">\1</span>', text)
    return re.sub(r"(^|>)([^<]*)", lambda part: part[1] + NOTICE_TEXT.sub(r'<span class="date">\g<0></span>', part[2]), text)


def keep_dates(markup: str) -> str:
    return re.sub(r'(<p class="meta[^"]*">)(.*?)(</p>)', lambda match: match[1] + re.sub(
        r"(^|>)([^<]*)", lambda text: text[1] + unbroken(text[2]), match[2])
        + match[3], markup, flags=re.S)


def block(key: str, title: str, rows: list[tuple], *, day: str, note: str = "", split: bool = False, extra: str = "",
          body: str | None = None, fold: str = "") -> str:
    states = [row_state(row[1], day) for row in rows if not (len(row) > 2 and row[2])]
    classes = [row[2] for row in rows if len(row) > 2 and row[2]]
    markup = [keep_dates(row[0]) for row in rows]
    head = (f'<section class="target-block" id="{key}" data-target-block{" data-split" if split else ""}>'
            f'<h2 tabindex="-1">{escape(title)} <span class="block-summary" data-block-summary>'
            f'{escape(summary_text(states, classes))}</span></h2>'
            + (keep_dates(f'<p class="meta">{note}</p>') if note else ""))
    if not rows:
        return head + extra + "</section>"
    if body is not None:
        return head + keep_dates(body) + extra + "</section>"
    if fold:
        return head + folded(fold, markup) + extra + "</section>"
    if split:
        return (head + f'<ul class="target-rows" data-active-list>{"".join(markup)}</ul>'
                '<details class="target-more" data-inactive hidden><summary>진료일에 시행 중이 아닌 개정 '
                '<span data-inactive-count></span>건</summary><ul class="target-rows" data-inactive-list></ul></details>'
                + extra + '</section>')
    return head + rows_list(markup) + extra + "</section>"


STRENGTH_TAIL = re.compile(r"_\(([^()]*(?:\([^()]*\)[^()]*)*)\)\s*$")


def product_groups(rows: list[dict], fetched_on: str) -> tuple[list[tuple], str]:
    grouped = defaultdict(list)
    for row in rows:
        grouped[row["ingredient_code"] or "주성분코드 없음"].append(row)
    order = sorted(grouped.items(), key=lambda item: (
        -sum(row["coverage"] in RUNNING for row in item[1]), -len(item[1]), item[0]))
    built, parts = [], []
    for code, members in order:
        members = sorted(members, key=lambda row: (row["coverage"] not in RUNNING, row["coverage"], row["name"],
                                                   row["insurance_code"]))
        made = [product_row(row, fetched_on) for row in members]
        built += made
        counts = Counter(row["coverage"] or "급여 구분 없음" for row in members)
        sample = next((row for row in members if row["coverage"] in RUNNING), members[0])
        strength = STRENGTH_TAIL.search(sample["name"])
        label = " · ".join(filter(None, (strength[1] if strength else "",
                                         *(f"{name} {counts[name]}" for name in sorted(counts, key=lambda name: (name not in RUNNING, name))),
                                         code)))
        parts.append(folded(label, [row[0] for row in made]))
    if len(parts) > GROUP_PREVIEW:
        parts[GROUP_PREVIEW:] = [f'<details class="target-more"><summary>주성분코드 {len(parts) - GROUP_PREVIEW}개 더 보기</summary>'
                                 + "".join(parts[GROUP_PREVIEW:]) + "</details>"]
    return built, "".join(parts)


def jump_links(entries: list[tuple[str, str, int]]) -> str:
    links = [f'<a href="#{key}">{escape(label)} <span data-jump-count>{count:,}</span></a>' for key, label, count in entries]
    return f'<nav class="target-jump meta" aria-label="이 쪽의 구성">{" · ".join(links)}</nav>'


def running_count(rows: list[tuple], day: str) -> int:
    states = [row_state(row[1], day) for row in rows]
    return sum(state == "시행 중" or bool(proven and proven[0] == "시행 중") for state, proven in states)


def more_codes(count: int) -> str:
    return f' <span class="date">외 {count - HEAD_CODES}개</span>' if count > HEAD_CODES else ""


def empty_line(titles: list[str]) -> str:
    if not titles:
        return ""
    return (f'<section class="target-empty" id="target-empty"><p class="meta">이 사이트에 자료 없음: '
            f'{escape(" · ".join(titles))}</p></section>')


def target_links(identifiers: list[str], slugs: dict, labels: dict) -> str:
    return " · ".join(f'<a href="{escape(ROOT + target_path(slugs[identifier]))}" data-coverage-link>'
                      f'{escape(labels[identifier])}</a>' for identifier in identifiers if identifier in slugs)


def target_page(target: dict, slug: str, *, lookup: dict, products: dict, permits: dict, hira_records: dict,
                fetched_on: str, mfds_checked: str, collected: str = "", slugs: dict | None = None,
                labels: dict | None = None, day: str = "", faq: list[dict] | None = None,
                newest_notices: dict | None = None) -> tuple[str, str]:
    label, level = target["label"], TARGET_TYPES[target["type"]]
    path = target_path(slug)
    day = day or today_kst()
    revisions = []
    for record in sorted(target["applies"], key=lambda record: (record["subject"]["valid_from"] or "", record["id"])):
        if found := lookup.get(record["subject"]["id"]):
            revisions.append(found)
    seen, current = set(), []
    for criterion, member, link_path in revisions:
        if link_path not in seen:
            seen.add(link_path)
            current.append((criterion_row(criterion, member, link_path, newest_notices=newest_notices), member))
    hira_rows = [(criterion_row(record, member, link_path), member)
                 for record, member, link_path in (hira_records[item] for item in target["hira"] if item in hira_records)]
    by_regimen = defaultdict(list)
    for record in target["regimens"]:
        by_regimen[(record["subject"].get("series"), record["subject"]["id"])].append(record)
    regimen_rows = [regimen_row(records, lookup, collected) for _, records in sorted(by_regimen.items())]
    related_rows = list({row[0]: row for row in (relation_row(record, lookup) for record in
                                                 sorted(target["related"], key=lambda record: record["id"]))}.values())
    candidate_rows = list(dict.fromkeys(relation_row(record, lookup, candidate=True)[0] for record in
                                        sorted(target["candidates"], key=lambda record: record["id"])))
    product_rows, product_body = product_groups([products[code] for code in target["products"]], fetched_on)
    ordered = sorted(target["permits"], key=lambda seq: (EXPORT_ONLY in permits[seq]["item_name"],
                                                         bool(permits[seq].get("cancel_date")), permits[seq]["item_name"], seq))
    permit_rows = [permit_row(permits[seq], mfds_checked) for seq in ordered]
    faq_rows = [faq_row(row) for row in faq or ()]
    exported = sum(EXPORT_ONLY in permits[seq]["item_name"] for seq in ordered)
    domestic = [row[0] for row in permit_rows[:len(permit_rows) - exported]]
    permit_body = (folded(f"허가 {len(domestic):,}건 보기", domestic) if domestic else "") + (
        folded(f"수출용 허가 {exported:,}건 보기", [row[0] for row in permit_rows[len(permit_rows) - exported:]])
        if exported else "")
    history = sorted({(criterion["effective_date"] or "", link_path): (criterion, member, link_path)
                      for criterion, member, link_path in [*revisions, *(hira_records[item] for item in target["hira"]
                                                                         if item in hira_records)]}.items(), reverse=True)
    history_rows, history_body = history_groups([entry for _, entry in history], newest_notices)
    parts_label = " + ".join(target["parts"]) if target["parts"] else ""
    codes = sorted(target["ingredient_codes"])
    names = sorted(target["korean_names"])
    forms = [form for form in target.get("forms", ()) if form != label]
    slugs, labels = slugs or {}, labels or {}
    combinations = target_links(sorted(target.get("combinations", ())), slugs, labels)
    parts_links = target_links([part for part in target["parts"] if part in slugs], slugs, labels)
    description = (f"{label}({level})의 진료일 기준 급여기준, 약가기준 품목 {len(product_rows):,}개, "
                   f"식약처 허가 {len(permit_rows):,}건과 관련 근거")
    canonical = SITE_URL + path
    head = [
        "<!doctype html>",
        '<html lang="ko"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">',
        f"<title>{escape(label)} · 약제 대상</title>",
        f'<meta name="description" content="{escape(description)}">',
        '<meta name="robots" content="index,follow">',
        icon_links(ROOT),
        *social_meta(f"{label} · 약제 대상", description, canonical, "article"),
        f'<link rel="canonical" href="{escape(canonical)}">',
        json_ld({"@context": "https://schema.org", "@type": "WebPage", "@id": canonical, "url": canonical,
                 "name": f"{label} · 약제 대상", "description": description, "inLanguage": "ko"}),
        f"<style>{compact_css('site.css')}{compact_css('criterion.css')}{compact_css('targets.css')}</style>"
        + coverage_style() + "</head><body>",
        f'<nav class="crumbs meta"><a href="{ROOT}" data-coverage-link>급여기준 변경 이력 검색</a> › 약제 대상</nav>',
        f"<main><h1>{escape(label)}</h1>",
        '<dl class="target-head">'
        f'<dt>수준</dt><dd>{escape(level)}{" (" + escape(parts_label) + ")" if parts_label and not parts_links else ""}'
        + (f" ({parts_links})" if parts_links else "") + "</dd>"
        + (f'<dt>포함 형태</dt><dd>{escape(" · ".join(forms))}</dd>' if forms else "")
        + (f'<dt>한글 성분명</dt><dd>{escape(" · ".join(names[:5]))}</dd>' if names else "")
        + (f'<dt>주성분코드</dt><dd>{escape(", ".join(codes[:HEAD_CODES]))}'
           f'{more_codes(len(codes))}</dd>' if codes else "")
        + (f'<dt>복합 성분</dt><dd>{combinations}</dd>' if combinations else "")
        + "</dl>",
        "__JUMP__",
        f'<p class="ingredient-search"><a href="{ROOT}?q={quote(label)}" data-coverage-link>이 대상으로 검색</a></p>',
        date_control(collected=collected),
    ]
    product_note = (f'출처 {link(SOURCE_PAGE, SOURCE_CREDIT)} · 조회일 {iso_date(fetched_on)}(다른 날은 확인 불가). '
                    '주성분코드(제형·함량)별로 묶고, 급여 행만 시행 여부를 표시합니다.' if fetched_on else "")
    blocks = [
        ("target-criteria", "진료일에 시행 중인 급여기준", current, running_count(current, day),
         {"split": True, "note": "보건복지부 「요양급여의 적용기준 및 방법에 관한 세부사항(약제)」에서 제목으로 이 대상을 가리키는 기준"}),
        ("target-hira", "심평원 약제 기준", hira_rows, len(hira_rows),
         {"note": "건강보험심사평가원 약제 급여기준" if hira_rows else ""}),
        ("target-history", "개정 이력", history_rows, len(history_rows), {"body": history_body}),
        ("target-relations", "관련 근거", [*regimen_rows, *related_rows], len(regimen_rows) + len(related_rows),
         {"note": "원문 대조를 통과한 확정 관계만 싣습니다. 항암요법은 건강보험심사평가원 책자의 쪽 링크만 겁니다.",
          "extra": candidate_list(candidate_rows)}),
        *([("target-faq", "심평원 항암제 FAQ", faq_rows, len(faq_rows),
            {"note": f'심평원 「{link(FAQ_BOARD, "암질환 사용약제 및 요법 FAQ")}」 게시물로 연결합니다. '
                     '게시판에 공공누리 표시가 없어 본문은 싣지 않습니다.'})] if faq_rows else []),
        ("target-products", "약가기준 품목", product_rows, len(product_rows), {"note": product_note, "body": product_body}),
        ("target-permits", "식약처 허가", permit_rows, len(permit_rows),
         {"body": permit_body, "note": f"식품의약품안전처 의약품안전나라 품목 허가 정보, 마지막 확인 {iso_date(mfds_checked)}"
                                       if mfds_checked else ""}),
    ]
    empty = [title for _, title, rows, _, options in blocks if not rows and not options.get("extra")]
    blocks = [entry for entry in blocks if entry[2] or entry[4].get("extra")]
    numbered = {key: f"{CIRCLED[index]} {title}" for index, (key, title, *_) in enumerate(blocks)}
    if hira_rows and current:
        blocks[0][4]["extra"] = (f'<p class="meta"><a href="#target-hira">{escape(numbered["target-hira"])} '
                                 f'{len(hira_rows):,}건 보기</a></p>')
    head[head.index("__JUMP__")] = jump_links([(key, numbered[key], count) for key, _, _, count, _ in blocks
                                               if count or key == "target-criteria"])
    body = [block(key, numbered[key], rows, day=day, **options) for key, _, rows, _, options in blocks]
    body.append(empty_line(empty))
    script = f'<script>{(ASSETS / "target-page.js").read_text(encoding="utf-8")}</script>'
    footer = ("</main>\n<footer>" + FOOTER_LABEL_PLACEHOLDER + f'<a href="{REPO_URL}">데이터 수집·검증 과정 보기</a></footer>')
    return path, "\n".join([*head, *body, footer, date_script(), script, "</body></html>"])


def history_groups(entries: list[tuple], newest_notices: dict | None) -> tuple[list[tuple], str]:
    groups = defaultdict(list)
    for criterion, member, link_path in entries:
        groups[link_path.split("#")[0]].append((criterion, member, link_path))
    rows, parts = [], []
    for page, items in groups.items():
        title = items[0][0]["title"]
        made = [(criterion_row(criterion, member, link_path, newest_notices=newest_notices, titled=False), member)
                for criterion, member, link_path in items]
        rows += made
        parts.append(f'<li class="history-group"><a href="{escape(page)}" data-coverage-link>{name_markup(title)}</a>'
                     f'<ul class="target-rows">{"".join(row[0] for row in made)}</ul></li>')
    return rows, f'<ul class="target-rows history-groups">{"".join(parts)}</ul>'


def target_pages(targets: dict, slugs: dict, *, groups, catalog, members, products, permits,
                 fetched_on: str, mfds_checked: str, footer: str, collected: str = "", faq: dict | None = None,
                 newest_notices: dict | None = None):
    lookup = record_lookup(groups, catalog, members or {})
    by_code = {row["insurance_code"]: row for row in products}
    by_seq = {item["item_seq"]: item for item in permits}
    paths = {entry["identity"]: entry["path"] for entry in catalog}
    hira_records = {}
    for group in groups:
        newest = group[0]
        if newest.get("hira_url") and not newest.get("series") and newest["identity"] in paths:
            member = revision_member(newest, members or {})
            hira_records[newest["identity"]] = (
                newest, member, f'{ROOT}{paths[newest["identity"]]}#{revision_fragment(newest, member)}')
    labels = {identifier: target["label"] for identifier, target in targets.items()}
    day = min(today_kst(), collected) if collected else today_kst()
    for identifier, target in sorted(targets.items()):
        path, page = target_page(target, slugs[identifier], lookup=lookup, products=by_code, permits=by_seq,
                                 hira_records=hira_records, fetched_on=fetched_on, mfds_checked=mfds_checked,
                                 collected=collected, slugs=slugs, labels=labels, day=day,
                                 faq=(faq or {}).get(identifier), newest_notices=newest_notices)
        yield path, page.replace(FOOTER_LABEL_PLACEHOLDER, footer) + "\n"
