from __future__ import annotations

import collections
import hashlib
import json
import re
import shutil
import unicodedata
from html import escape as html_escape
from pathlib import Path
from urllib.parse import quote, unquote, urlsplit, urlunsplit

from drug_criteria.infra.common import BASE
from drug_criteria.contracts.criteria_constants import ACTION_LABELS, FORM_SUFFIX, KOREAN_MARKERS, ROLE_ORDER
from drug_criteria.site.presentation.criterion import criterion_wrapper
from drug_criteria.site.data import HANGUL, TITLE_NAME_MAX, annex_page_path, iso_date, title_head
from drug_criteria.parsing.tables import body_views, human_view, walk_tables


ASSETS = BASE / "drug_criteria" / "site" / "assets"
SITE_URL = "https://rxcodelab.github.io/korea-drug-reimbursement-criteria/"
SITE_NAME = "약제 급여기준 변경 이력 검색"
REPO_URL = "https://github.com/RxCodeLab/korea-drug-reimbursement-criteria"
DB_DOWNLOAD_URL = REPO_URL + "/releases/latest/download/criteria.db"
OG_IMAGE = "og.png"
BRANDS_SHOWN = 3
FOOTER_LABEL_PLACEHOLDER = "__FOOTER_LABEL__"


def compact_css(name: str) -> str:
    return "".join((ASSETS / name).read_text(encoding="utf-8").splitlines())


HTML = r'''<!doctype html>
<html lang="ko"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>약제 급여기준 변경 이력 검색 - 건강보험 약제 급여기준·식약처 허가사항 조회</title>
__HEAD_META__
<style>
__BASE_CSS__
__SEARCH_CSS__
</style></head><body>
<h1>약제 급여기준 변경 이력 검색</h1>
<div class="bar"><div class="bar-input" role="search" aria-label="약제 급여기준 검색"><input id="q" type="search" autocomplete="off" placeholder="성분명·제품명·시행일" aria-label="검색어" aria-describedby="query-help" enterkeyhint="search"><p id="query-help">시행일 형식 <span>YYYY-MM-DD</span></p></div><nav class="result-navigation" aria-label="검색 결과 바로가기"><p id="result-counts" role="status"></p></nav></div>
<div id="search-guidance">
<p class="scope">보건복지부 고시·심평원 보험인정기준과 식약처 허가사항을 찾습니다.</p>
<p>입력한 문구가 포함된 결과를 바로 표시합니다.</p>
</div>
__INTRO__
<div id="search-recovery" aria-live="polite"></div>
<main><div id="status" class="meta" aria-live="polite"><p>급여기준 검색 자료를 불러오는 중…</p></div>
<div id="results"></div><div id="section-recovery"></div></main>
<aside id="search-resources">__DRUG_CATALOG__<p id="catalog-stats" class="meta"></p></aside>
<footer>__FOOTER_LABEL__<a href="https://github.com/RxCodeLab/korea-drug-reimbursement-criteria">데이터 수집·검증 과정 보기</a></footer>
<script>
__SEARCH_JS__
</script></body></html>'''


def latest_notice_label(documents: list[dict]) -> str:
    latest = ("", "")
    for document in documents:
        version = document.get("version") or {}
        key = (str(version.get("발령일자") or ""), str(version.get("발령번호") or ""))
        if key[0] > latest[0]:
            latest = key
    if not latest[0]:
        return ""
    date = f"{latest[0][:4]}-{latest[0][4:6]}-{latest[0][6:8]}"
    return f"수록 고시 중 최근 발령일: {html_escape(date)} · "


def last_success_label(status_path: Path) -> str:
    """Last successful collection date only; never expose failures or attempts."""
    if not status_path.is_file():
        return ""
    try:
        status = json.loads(status_path.read_text(encoding="utf-8"))
        raw_date = str(status["last_success_date"])
    except (ValueError, KeyError, TypeError, json.JSONDecodeError):
        raise RuntimeError(f"malformed {status_path}") from None
    if not raw_date:
        return ""
    date = f"{raw_date[:4]}-{raw_date[4:6]}-{raw_date[6:8]}"
    return f"마지막 수집 성공: {html_escape(date)} · "


SLUG_STRIP = re.compile("[^0-9a-z가-힣]+")


def slugify(title: str) -> str:
    slug = SLUG_STRIP.sub("-", title.casefold()).strip("-")
    return slug[:80].rstrip("-") or "criteria"


def identity_slug(block_identity: str) -> str:
    """Slug from block_identity, so URLs survive title changes.

    NFKC keeps identities differing only by Roman numerals (Ⅷ/Ⅸ) from collapsing into one slug.
    """
    return slugify(unicodedata.normalize("NFKC", block_identity).replace("[", "").replace("]", "-"))


def page_slugs(identities: list[str]) -> dict[str, str]:
    """Colliding slugs all get a hash suffix, so URLs do not depend on ordering."""
    base = {identity: identity_slug(identity) for identity in identities}
    counts: dict[str, int] = {}
    for slug in base.values():
        counts[slug] = counts.get(slug, 0) + 1
    return {
        identity: slug if counts[slug] == 1 else f"{slug}-{hashlib.sha256(identity.encode('utf-8')).hexdigest()[:6]}"
        for identity, slug in base.items()
    }


def json_ld(value: dict) -> str:
    text = json.dumps(value, ensure_ascii=False, separators=(",", ":")).replace("<", "\\u003c")
    return f'<script type="application/ld+json">{text}</script>'


def social_meta(title: str, description: str, url: str, kind: str) -> list[str]:
    tags = [
        f'<meta property="og:type" content="{kind}">',
        f'<meta property="og:site_name" content="{SITE_NAME}">',
        '<meta property="og:locale" content="ko_KR">',
        f'<meta property="og:title" content="{html_escape(title)}">',
        f'<meta property="og:description" content="{html_escape(description)}">',
        f'<meta property="og:url" content="{html_escape(url)}">',
    ]
    if (ASSETS / OG_IMAGE).is_file():
        tags += [
            f'<meta property="og:image" content="{SITE_URL}{OG_IMAGE}">',
            '<meta property="og:image:width" content="1200"><meta property="og:image:height" content="630">',
            '<meta name="twitter:card" content="summary_large_image">',
        ]
    return tags


def korean_suffix(names: dict | None) -> str:
    """' (다파글리플로진)': the 식약처 ingredient name, added after the notice's own title, never in place of it."""
    korean = (names or {}).get("ingredient", "")
    if not korean or len(korean) > TITLE_NAME_MAX or not HANGUL.search(korean):
        return ""
    return f" ({korean})"


def page_heading(title_text: str, names: dict | None) -> str:
    return f"{title_text} 급여기준 변경 이력{korean_suffix(names)}"


def page_description(items: list[dict], names: dict | None) -> str:
    newest = items[0]
    name = (title_head(newest["title"]) or newest["title"]) + korean_suffix(names)
    text = (f"{name} 급여기준. 최근 개정 {iso_date(newest['effective_date'])} 시행"
            f"(고시 제{newest['notice_number']}호), 개정 이력 {len(items)}건.")
    if names and names["brands"]:
        text += f" 허가 품목: {', '.join(brand for brand, _ in names['brands'][:BRANDS_SHOWN])} 등."
    text += " " + " ".join(newest["body"].split())
    return text if len(text) <= 160 else text[:159].rstrip() + "…"


NOTICE_HEADING = rf"(?:^|(?<=[\r\n]))([ \t]{{0,2}}(?:[{KOREAN_MARKERS}]|[1-9][0-9]?)\.)[ \t]+\S[^\r\n]*"
NOTICE_LINE_BREAK = r"(?:\r\n|\r(?!\n)|\n)"
HIRA_BODY_PARTS = rf"{NOTICE_HEADING}|{NOTICE_LINE_BREAK}(?:[ \t]*{NOTICE_LINE_BREAK})+"
SENTENCE_END = r"(?:[.!?。！？]|함|됨|임|있음|없음|한다|된다|있다|없다)[ \t]*$"


def notice_body_html(body: str, hira: bool, has_sections: bool | None = None) -> tuple[str, bool]:
    matches = list(re.finditer(HIRA_BODY_PARTS if hira else NOTICE_HEADING, body))
    if has_sections is None:
        has_sections = sum(match[1] is not None for match in matches) >= 2
    parts = []
    start = 0
    for match in matches:
        part, marker = match[0], match[1]
        if marker and not hira and not has_sections:
            continue
        styled = marker if marker and hira and re.search(SENTENCE_END, part) else part
        css_class = "notice-heading" if marker else "notice-paragraph-gap"
        parts.append(html_escape(body[start:match.start()]))
        parts.append(f'<span class="{css_class}">{html_escape(styled)}</span>')
        start = match.start() + len(styled)
    parts.append(html_escape(body[start:]))
    return "".join(parts).replace("\r", "&#13;"), has_sections


def table_html(view: dict, anchor: str) -> str:
    rows = view["rows"]
    columns = sum(cell["colSpan"] for cell in rows[0])
    matrix = any(cell["check"] for row in rows for cell in row)
    grouped_matrix = matrix and columns > 2 and rows[0][0]["colSpan"] == 2
    layout = {1: ' data-single', 2: ' data-pair'}.get(columns, '')
    if grouped_matrix:
        layout = ' data-matrix'
    parts = [f'<div class="notice-table" id="{anchor}"{layout}>']
    style = f' style="--drug-columns:{columns - 2}"' if grouped_matrix else ''
    parts.extend([
        f'<div class="table-scroll" tabindex="0" role="region" aria-labelledby="{anchor}-caption">',
        f'<table{style}><caption id="{anchor}-caption"><span>{html_escape(view["caption"])}</span></caption>',
    ])
    if grouped_matrix:
        parts.append(f'<colgroup><col class="table-matrix-group"><col class="table-matrix-row">'
                     f'<col span="{columns - 2}"></colgroup>')
    for tag, rows in (("thead", view["rows"][:view["headers"]]), ("tbody", view["rows"][view["headers"]:])):
        if not rows:
            continue
        parts.append(f"<{tag}>")
        for row in rows:
            parts.append("<tr>")
            for cell in row:
                element = "th" if cell["scope"] else "td"
                attributes = ""
                if cell["scope"]:
                    attributes = f' id="{anchor}-h{cell["header_id"]}"'
                    if cell["scope"] in {"col", "row"}:
                        attributes += f' scope="{cell["scope"]}"'
                elif cell.get("headers"):
                    ids = " ".join(f"{anchor}-h{index}" for index in cell["headers"])
                    attributes = f' headers="{ids}"'
                first = " data-first" if cell["first"] else ""
                check = '<span class="table-check" aria-hidden="true">✓ </span>' if cell["check"] else ""
                parts.append(f'<{element}{attributes}{first} rowspan="{cell["rowSpan"]}" colspan="{cell["colSpan"]}">'
                             f'{check}{html_escape(cell["text"]).replace(chr(13), "&#13;")}</{element}>')
            parts.append("</tr>")
        parts.append(f"</{tag}>")
    parts.append("</table></div></div>")
    return "".join(parts)


def criterion_body_html(record: dict, hira: bool, revision_id: str, visible_title: str = "") -> tuple[str, bool]:
    if not record.get("tables"):
        body, has_sections = notice_body_html(record["body"], hira)
        return f'<pre class="notice-body">\n{body}</pre>', has_sections
    sections = body_views(record["body"], record["tables"], record["title"])
    has_sections = sum(len(re.findall(NOTICE_HEADING, part)) for part in sections if isinstance(part, str)) >= 2
    html = []
    number = 0
    for part in sections:
        if isinstance(part, str):
            if part:
                prose, _ = notice_body_html(part, hira, has_sections)
                html.append(f'<pre class="notice-body">\n{prose}</pre>')
        else:
            number += 1
            html.append(table_html(part, f"{revision_id}-table-{number}"))
    visible_body = "\n".join(
        part if isinstance(part, str) else "\n".join(
            [part["caption"], *(cell["text"] for row in part["rows"] for cell in row)])
        for part in sections
    )
    class_no = record.get("class_no")
    original_tables = []
    omitted_wrapper = False
    for table in walk_tables(record["tables"]):
        if "view" not in table or table["view"]["inline"]:
            continue
        if visible_title and criterion_wrapper(table, visible_title, class_no, visible_body):
            omitted_wrapper = True
        else:
            original_tables.append(human_view(table, record["title"]))
    if omitted_wrapper:
        html.insert(0, f'<p class="meta">구분 [{html_escape(class_no)}] · 세부인정기준 및 방법</p>')
    if original_tables:
        html.append('<details class="table-source"><summary>고시 원문 표</summary>')
        html.extend(table_html(view, f"{revision_id}-table-{index}")
                    for index, view in enumerate(original_tables, number + 1))
        html.append("</details>")
    return f'<div class="notice-content">{"".join(html)}</div>', has_sections


def official_hira_url(url: str) -> str:
    if (not isinstance(url, str) or re.search(r"[\\\x00-\x20\x7f]", url)
            or not re.match(r"https://[a-z.]+(?::[0-9]*)?(?:[/?#]|$)", url, re.ASCII | re.IGNORECASE)):
        return ""
    try:
        parsed = urlsplit(url)
        if (parsed.scheme == "https" and parsed.hostname in ("www.hira.or.kr", "repository.hira.or.kr")
                and parsed.username is None and parsed.password is None and parsed.port in (None, 443)):
            return urlunsplit(("https", parsed.hostname, parsed.path or "/", parsed.query, parsed.fragment))
    except ValueError:
        return ""
    return ""


def criteria_page(newest: dict, items: list[dict], url_path: str, names: dict | None = None,
                  related: list[tuple[str, str]] = (), siblings: list[tuple[str, str]] = (),
                  heading: str | None = None, class_label: str | None = None) -> str:
    title = newest["title"]
    heading = heading or page_heading(title_head(title) or title, names)
    description = page_description(items, names)
    canonical = SITE_URL + url_path
    modified = iso_date(max(record["notice_date"] for record in items))
    graph = [
        {"@type": "WebPage", "@id": canonical, "url": canonical, "name": heading, "description": description,
         "inLanguage": "ko", "isPartOf": {"@id": SITE_URL + "#website"},
         **({"dateModified": modified} if modified else {})},
        {"@type": "BreadcrumbList", "itemListElement": [
            {"@type": "ListItem", "position": 1, "name": SITE_NAME, "item": SITE_URL},
            {"@type": "ListItem", "position": 2, "name": title, "item": canonical},
        ]},
    ]
    parts = [
        '<!doctype html>',
        '<html lang="ko"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1">',
        f"<title>{html_escape(heading)}</title>",
        f'<meta name="description" content="{html_escape(description)}">',
        '<meta name="robots" content="index,follow">',
        *social_meta(heading, description, canonical, "article"),
        f'<link rel="canonical" href="{html_escape(canonical)}">',
        json_ld({"@context": "https://schema.org", "@graph": graph}),
        f"<style>{compact_css('site.css')}{compact_css('criterion.css')}</style></head><body>",
        f'<nav class="crumbs meta"><a href="../">{SITE_NAME}</a> › '
        f'{html_escape(class_label or newest["class_header"] or "[" + newest["class_no"] + "]")}</nav>',
        f"<main><h1>{html_escape(title)}</h1>",
    ]
    facts = ["기준 1건 수록" if len(items) == 1 and newest.get("hira_url") else f"개정 이력 {len(items)}건"]
    context = [f'<p class="meta">{" · ".join(facts)}</p>']
    if names:
        brands = ", ".join(html_escape(brand + (f"({state})" if state else "")) for brand, state in names["brands"][:BRANDS_SHOWN])
        # The search box takes one phrase: combinations use their first English name, others the first Korean name.
        query = (re.findall(r"[A-Za-z0-9]+", title_head(title))[0] if " + " in names["ingredient"]
                 else names["ingredient"].split(" · ")[0])
        context.append(
            f'<p class="meta permit-names">식약처 허가 성분명: {html_escape(names["ingredient"])}'
            + (f" · 허가 품목: {brands} 등" if brands else "")
            + f'</p><p class="ingredient-search"><a href="../?q={quote(query)}">이 성분으로 검색</a></p>'
        )
    for number, record in enumerate(items, 1):
        date = record["effective_date"]
        hira = bool(record.get("hira_url"))
        notice_url = ("https://www.law.go.kr/LSW/admRulLsInfoP.do?admRulSeq="
                      + quote(str(record["sequence"])))
        source_label = "보건복지부 고시 원문"
        source_prefix = ""
        if hira:
            notice_url = official_hira_url(record["hira_url"])
            source_label = "건강보험심사평가원 보험인정기준"
            source_prefix = "기준 본문 출처 · "
        source = (f'<a href="{html_escape(notice_url)}" target="_blank" rel="noopener">{source_label}</a>'
                  if notice_url else source_label)
        revision_id = f"revision-{number}"
        raw_body = record["body"]
        body, has_sections = criterion_body_html(record, hira, revision_id, record["title"])
        revision_title = (f'<p class="revision-title">{html_escape(record["title"])}</p>'
                          if record["title"] != title else "")
        back_link = ""
        if has_sections or len(raw_body) >= 600:
            back_link = f'<a href="#{revision_id}">시행일·원문 링크로 돌아가기</a>'
        action = html_escape(record["action"])
        badge = '<span class="badge">수록 기준</span>' if hira else ""
        if not hira and record is newest:
            badge = '<span class="badge" data-kind="latest">최신</span>'
        if not hira or record["action"] != "기준":
            badge += f'<span class="badge" data-kind="{action}">{action}</span>'
        notice_prefix = "· 관련 " if hira else ""
        recent = (f'<span>최근 개정 {html_escape(iso_date(newest["effective_date"]))} 시행</span>'
                  if number == 1 and record is not newest else "")
        parts.append(
            f'<article data-title="{html_escape(record["title"])}" data-date="{html_escape(date)}" '
            f'data-notice="{html_escape(record["notice_number"])}" data-url="{html_escape(notice_url)}">'
            f'<h2 id="{revision_id}" tabindex="-1"><span class="revision-date">{html_escape(iso_date(date))} 시행</span> '
            f'<span class="revision-date">{notice_prefix}고시 제{html_escape(record["notice_number"])}호</span> '
            f'<span class="revision-badges">{badge}</span>{recent}</h2>'
            f'{revision_title}<p class="meta">{source_prefix}{source}</p>'
            f'{body}{back_link}</article>'
        )
        if number == 1 and related:
            links = ", ".join(f'<a href="{path}">{html_escape(label)}</a>' for label, path in related)
            parts.append(f'<p class="meta general-principles">함께 적용되는 일반원칙: {links}</p>')
    parts.append('<div class="criterion-context">' + "".join(context) + '</div>')
    if siblings:
        links = "".join(f'<li><a href="{path}">{html_escape(label)}</a></li>' for label, path in siblings)
        parts.append(f'<section class="siblings"><h2>같은 분류의 급여기준</h2><ul>{links}</ul></section>')
    parts.append("</main>\n<footer>" + FOOTER_LABEL_PLACEHOLDER + '<a href="'
                 + REPO_URL + '">데이터 수집·검증 과정 보기</a></footer>')
    if any('class="notice-table"' in part for part in parts):
        parts.append(f'<script>{(ASSETS / "table-view.js").read_text(encoding="utf-8")}'
                     'for(const article of document.querySelectorAll("article[data-title]")){'
                     'const {title,date,notice,url}=article.dataset;'
                     'for(const table of article.querySelectorAll(".notice-table"))'
                     'NoticeTables.detail(table,{title,effective_date:date,notice_number:notice,url});'
                     '}</script>')
    parts.append("</body></html>")
    return chr(10).join(parts)


GENERAL_CLASS = "[일반원칙]"


def unique_titles(groups: list[list[dict]], names: dict[str, dict]) -> dict[str, str]:
    """Page headings that differ between pages: the notice's title without its product list, then the full
    title, then the full title with the class number."""
    choices = [
        lambda items: title_head(items[0]["title"]) or items[0]["title"],
        lambda items: items[0]["title"],
        lambda items: f'{items[0]["title"]} [{items[0]["class_no"]}]',
    ]
    titles: dict[str, str] = {}
    pending = groups
    for choose in choices:
        heading = lambda items: page_heading(choose(items), names.get(items[0]["identity"]))
        counts = collections.Counter(heading(items) for items in pending)
        taken = set(titles.values())
        for items in pending:
            title = heading(items)
            if (counts[title] == 1 and title not in taken) or choose is choices[-1]:
                titles[items[0]["identity"]] = title
        pending = [items for items in pending if items[0]["identity"] not in titles]
    return titles


def build_criteria_pages(groups: list[list[dict]], footer_label: str,
                         names: dict[str, dict] | None = None, *,
                         class_headings: dict[str, str], public: Path) -> list[dict]:
    """Writes one page per criterion and returns catalog entries (title, path, class_header, class_no, lastmod)."""
    names = names or {}
    output = public / "criteria"
    if output.exists():
        shutil.rmtree(output)
    slugs = page_slugs([items[0]["identity"] for items in groups])
    titles = unique_titles(groups, names)
    headings = {**class_headings, "일반원칙": "일반원칙"}
    entries = [{
        "identity": items[0]["identity"],
        "title": items[0]["title"],
        "path": f"criteria/{quote(slugs[items[0]['identity']])}.html",
        "class_no": items[0]["class_no"],
        "class_header": headings.get(items[0]["class_no"], f'[{items[0]["class_no"]}]'),
        "lastmod": iso_date(max(record["notice_date"] for record in items)),
    } for items in groups]
    by_class: dict[str, list[dict]] = collections.defaultdict(list)
    for entry in entries:
        by_class[entry["class_no"]].append(entry)
    general = by_class.get("일반원칙", [])
    own = lambda other: other["path"].removeprefix("criteria/")
    for items, entry in zip(groups, entries):
        newest = items[0]
        # A criterion cites the general principles it depends on as '[일반원칙] 이름'.
        body = " ".join(newest["body"].split())
        related = [(other["title"], own(other)) for other in general
                   if other is not entry and f"{GENERAL_CLASS} {' '.join(other['title'].split())}" in body]
        siblings = [(other["title"], own(other)) for other in by_class[entry["class_no"]]
                    if entry["class_no"] != "미상" and other is not entry]
        page = criteria_page(newest, items, entry["path"], names.get(entry["identity"]), related, siblings,
                             titles[entry["identity"]], entry["class_header"])
        output.mkdir(parents=True, exist_ok=True)
        (output / f"{slugs[entry['identity']]}.html").write_text(
            page.replace(FOOTER_LABEL_PLACEHOLDER, footer_label) + chr(10), encoding="utf-8")
    return entries


def write_page_redirects(catalog: list[dict], mapping_path: Path, *, public: Path) -> None:
    if not mapping_path.exists():
        return

    redirects = json.loads(mapping_path.read_text(encoding="utf-8"))
    criteria_paths = {unquote(entry["path"]) for entry in catalog}
    for old_slug, new_slug in redirects.items():
        if not re.fullmatch(r"[0-9a-z가-힣]+(?:-[0-9a-z가-힣]+)*", old_slug):
            raise ValueError(f"이전 기준 주소 형식이 잘못되었습니다: {old_slug}")
        if f"criteria/{old_slug}.html" in criteria_paths:
            raise ValueError(f"이전 기준 주소가 실제 기준 페이지와 겹칩니다: {old_slug}")
        if f"criteria/{new_slug}.html" not in criteria_paths:
            raise ValueError(f"이동할 기준 페이지가 생성되지 않았습니다: {old_slug} → {new_slug}")

    for old_slug, new_slug in redirects.items():
        target = f"{quote(new_slug)}.html"
        page = f"""<!doctype html>
<html lang="ko">
<head>
<meta charset="utf-8">
<title>기준 주소 변경</title>
<meta http-equiv="refresh" content="0; url={target}">
<link rel="canonical" href="{target}">
<meta name="robots" content="noindex">
</head>
<body>
<a href="{target}">이 기준은 새 주소로 옮겨졌습니다</a>
</body>
</html>
"""
        (public / "criteria" / f"{old_slug}.html").write_text(page, encoding="utf-8")


def class_sort_key(class_no: str) -> tuple:
    return (0, 0) if not class_no.isdigit() else (1, int(class_no))


def static_drug_list(catalog: list[dict]) -> str:
    """Static list of criteria pages grouped by class, so crawlers can reach them without JS."""
    if not catalog:
        return ""
    by_class: dict[str, list[dict]] = collections.defaultdict(list)
    for entry in catalog:
        by_class[entry["class_no"]].append(entry)
    sections = "".join(
        f'<h3>{html_escape(by_class[class_no][0]["class_header"])}</h3><ul>'
        + "".join(f'<li><a href="{entry["path"]}">{html_escape(entry["title"])}</a></li>' for entry in by_class[class_no])
        + "</ul>"
        for class_no in sorted(by_class, key=class_sort_key)
    )
    return (f'<details class="catalog"><summary><h2>전체 수록 기준 목록 {len(catalog):,}개</h2></summary>'
            f"{sections}</details>")


def write_crawler_files(pages: list[tuple[str, str]], *, public: Path) -> None:
    """Takes (url, lastmod) pairs. robots.txt has no effect on a project page; it only documents the sitemap."""
    urls = "".join(
        f"<url><loc>{html_escape(url)}</loc>" + (f"<lastmod>{html_escape(lastmod)}</lastmod>" if lastmod else "") + "</url>"
        for url, lastmod in pages
    )
    sitemap_lines = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        f'<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">{urls}</urlset>',
        "",
    ]
    (public / "sitemap.xml").write_text(chr(10).join(sitemap_lines), encoding="utf-8")
    robots_lines = ["User-agent: *", "Allow: /", "", f"Sitemap: {SITE_URL}sitemap.xml", ""]
    (public / "robots.txt").write_text(chr(10).join(robots_lines), encoding="utf-8")


def copy_static_files(site_files: Path, *, public: Path) -> None:
    if (ASSETS / OG_IMAGE).is_file():
        shutil.copyfile(ASSETS / OG_IMAGE, public / OG_IMAGE)
    if not site_files.is_dir():
        return
    for source in site_files.rglob("*"):
        if source.is_file() and source.name != "README.txt":
            target = public / source.relative_to(site_files)
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source, target)


def search_script() -> str:
    files = (ASSETS / "search-ui" / "order.txt").read_text(encoding="utf-8").splitlines()
    return "".join((ASSETS / name).read_text(encoding="utf-8") for name in files).strip()


def search_chips(examples: list[tuple[str, str]]) -> str:
    return "".join(
        f'<button type="button" data-q="{html_escape(query)}">{html_escape(label)}</button>' for query, label in examples
    )


def intro_html(documents: list[dict]) -> str:
    latest_effective = latest_effective_date(documents)
    if not latest_effective:
        chips = [("다파글리플로진", "다파글리플로진"), ("자렐토", "자렐토")]
        return f'<section id="intro" class="intro"><p class="examples">예시 {search_chips(chips)}</p></section>'
    entries = [entry for document in documents if str(document["version"]["시행일자"]) == latest_effective
               for entry in document["entries"] if entry["class_no"] and entry["class_no"] != "일반원칙"]
    ingredients = {}
    for action in ("신설", "변경"):
        for entry in entries:
            ingredient = FORM_SUFFIX.sub("", title_head(entry["title"])) if entry["action"] == action else ""
            if ingredient:
                ingredients.setdefault(" ".join(ingredient.lower().split()), ingredient)
    date = iso_date(latest_effective)
    chips = [(name, name) for name in list(ingredients.values())[:4]] + [(date, f"{date} 시행분")]
    return f'<section id="intro" class="intro"><p class="examples">예시 {search_chips(chips)}</p></section>'


INDEX_DESCRIPTION = ("건강보험 약제 급여기준(보건복지부 고시 「요양급여의 적용기준 및 방법에 관한 세부사항(약제)」)의 "
                     "신설·변경·삭제 이력을 성분명(한글·영문), 제품명, 시행일, 고시번호로 조회합니다. "
                     "식약처 허가 효능·효과(적응증)와 그 변경 이력도 함께 보여 줍니다.")


def index_head(latest_notice: str) -> str:
    website = {"@type": "WebSite", "@id": SITE_URL + "#website", "name": SITE_NAME, "url": SITE_URL,
               "description": INDEX_DESCRIPTION, "inLanguage": "ko"}
    dataset = {
        "@type": "Dataset", "name": "약제 급여기준 변경 이력 데이터", "url": SITE_URL, "inLanguage": "ko",
        "description": ("보건복지부 고시 「요양급여의 적용기준 및 방법에 관한 세부사항(약제)」의 시행일별 급여기준 "
                        "원문과 신설·변경·삭제 이력. 국가법령정보센터 Open API에서 수집해 검증한 SQLite 파일입니다."),
        "isBasedOn": "https://www.law.go.kr/",
        "distribution": {"@type": "DataDownload", "encodingFormat": "application/vnd.sqlite3", "contentUrl": DB_DOWNLOAD_URL},
        **({"dateModified": latest_notice} if latest_notice else {}),
    }
    return chr(10).join([
        f'<meta name="description" content="{INDEX_DESCRIPTION}">',
        '<meta name="robots" content="index,follow">',
        *social_meta(SITE_NAME, INDEX_DESCRIPTION, SITE_URL, "website"),
        f'<link rel="canonical" href="{SITE_URL}">',
        json_ld({"@context": "https://schema.org", "@graph": [website, dataset]}),
    ])


def latest_notice_date(documents: list[dict]) -> str:
    return iso_date(max((str(document["version"].get("발령일자") or "") for document in documents), default=""))


def latest_effective_date(documents: list[dict]) -> str:
    return max((str(document["version"]["시행일자"]) for document in documents), default="")


def render_index_page(catalog: list[dict], footer_label: str, documents: list[dict] | None = None,
                      latest_notice: str = "", mfds_build: str = "", *, product_suffixes: tuple[str, ...]) -> str:
    role_ranks = {role: rank for rank, role in enumerate(ROLE_ORDER)}
    return (
        HTML.replace("__HEAD_META__", index_head(latest_notice))
        .replace("__BASE_CSS__", compact_css("site.css"))
        .replace("__SEARCH_CSS__", (ASSETS / "search.css").read_text(encoding="utf-8").rstrip("\n"))
        .replace("__INTRO__", intro_html(documents or []))
        .replace("__SEARCH_JS__", search_script())
        .replace("__ACTION_LABELS__", json.dumps(ACTION_LABELS, ensure_ascii=False, separators=(",", ":")))
        .replace("__ROLE_RANKS__", json.dumps(role_ranks, ensure_ascii=False, separators=(",", ":")))
        .replace("__MFDS_BUILD__", json.dumps(mfds_build))
        .replace("__PRODUCT_SUFFIXES__", json.dumps(product_suffixes, ensure_ascii=False, separators=(",", ":")))
        .replace(FOOTER_LABEL_PLACEHOLDER, footer_label)
        .replace("__DRUG_CATALOG__", static_drug_list(catalog))
    )


def write_annex_pages(documents: list[dict], footer_label: str, *, public: Path) -> None:
    for document in documents:
        version = document["version"]
        for entry in document["entries"]:
            if entry["class_no"] or not entry.get("tables"):
                continue
            path = annex_page_path(entry)
            record = {**entry, "action": "별지", "effective_date": version["시행일자"],
                      "notice_date": version["발령일자"], "notice_number": version["발령번호"],
                      "sequence": version["행정규칙일련번호"]}
            page = criteria_page(record, [record], path, class_label="별지")
            (public / path).write_text(page.replace(FOOTER_LABEL_PLACEHOLDER, footer_label), encoding="utf-8")
