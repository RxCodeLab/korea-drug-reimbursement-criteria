from __future__ import annotations

import collections
import re
from html import escape as html_escape
from urllib.parse import quote, unquote

from drug_criteria.contracts.coverage_dates import notice_fragment, revision_fragment, revision_member
from drug_criteria.contracts.site_series import (
    attachment_label, book_page_label, notice_heading, notice_history_lines, notice_member, series_evidence,
    series_revision_date,
)
from drug_criteria.search.names import HANGUL, iso_date, title_head
from drug_criteria.site.assets import ASSETS, compact_css, icon_links
from drug_criteria.site.coverage import coverage_style, date_control, date_script, state_markup
from drug_criteria.site.metadata import FOOTER_LABEL_PLACEHOLDER, json_ld, social_meta
from drug_criteria.site.presentation.body import criterion_body_html
from drug_criteria.site.urls import REPO_URL, SITE_NAME, SITE_URL, official_hira_url, page_slugs


BRANDS_SHOWN = 3
TITLE_NAME_MAX = 20
def korean_suffix(names: dict | None) -> str:
    """' (다파글리플로진)': the 식약처 ingredient name, added after the notice's own title, never in place of it."""
    korean = (names or {}).get("ingredient", "")
    if not korean or len(korean) > TITLE_NAME_MAX or not HANGUL.search(korean):
        return ""
    return f" ({korean})"


def page_heading(title_text: str, names: dict | None) -> str:
    return f"{title_text} 급여기준 변경 이력{korean_suffix(names)}"


DATED_KINDS = ("신설", "변경", "삭제")
BOOK_SOURCES = {"hira_onc": "심평원 항암요법", "hira_guideline": "심평원 심사지침"}
CURRENT_NOTE = '<span class="notice-current" data-notice-current hidden></span>'


def revision_date(record):
    return series_revision_date(record, iso_date)


def related_heading(names: dict | None, related) -> str:
    return " · ".join(label for label, present in (("허가 성분·품목", names), ("함께 적용되는 일반원칙", related)) if present)


def kind_date(record: dict) -> str:
    if record.get("effective_date") and record.get("action") in DATED_KINDS and not record.get("hira_url"):
        return f'{iso_date(record["effective_date"])} 시행 · {record["action"]}'
    return revision_date(record)


def stale_notice(record: dict, member: dict | None, newest_notices: dict | None) -> bool:
    newest = (newest_notices or {}).get(record.get("series") or "")
    return bool(member and newest and not record.get("hira_url") and record.get("series") in (None, "", "mohw_benefit")
                and str(record["sequence"]).split(":")[0] != newest)


def page_description(items: list[dict], names: dict | None) -> str:
    newest = items[0]
    if newest.get("series"):
        return f'{newest["series_label"]} · {newest["title"]} · 수록 이력 {len(items)}건'
    name = (title_head(newest["title"]) or newest["title"]) + korean_suffix(names)
    if newest.get("attribution"):
        return f"{name} · 건강보험심사평가원 보험인정기준"
    text = (f"{name} 급여기준. 최근 개정 {iso_date(newest['effective_date'])} 시행"
            f"(고시 제{newest['notice_number']}호), 개정 이력 {len(items)}건.")
    if names and names["brands"]:
        text += f" 허가 품목: {', '.join(brand for brand, _ in names['brands'][:BRANDS_SHOWN])} 등."
    text += " " + " ".join(newest["body"].split())
    return text if len(text) <= 160 else text[:159].rstrip() + "…"


def successor_markup(step, paths):
    if not step.get("successor_title"):
        return ""
    path = (paths or {}).get(step.get("successor"))
    name = html_escape(step["successor_title"])
    link = f'<a href="{html_escape(path)}" data-coverage-link>{name}</a>' if path else name
    scope = f' · {html_escape(step["successor_scope"])}' if step.get("successor_scope") else ""
    return f' (대체 요법: {link}{scope})'


def succession_markup(link) -> str:
    relation, target = link
    effective = target["effective"]
    domain = html_escape(target["domain"])
    if relation == "successor":
        label = f"{iso_date(effective)}부터 이어지는 기준"
        status = f"선택한 진료일에는 이 기준이 종료되고 {domain} 기준으로 이어졌습니다."
    else:
        label = f"{iso_date(effective)} 이전 기준"
        status = f"선택한 진료일은 이 기준의 시행 전입니다. 이전 {domain} 기준을 확인하세요."
    href = html_escape(target["page_path"].removeprefix("criteria/"))
    return (f'<p class="meta criterion-succession" data-succession data-relation="{relation}" '
            f'data-effective="{html_escape(effective)}" data-status="{status}">{label}: '
            f'<a href="{href}" data-coverage-link>{html_escape(target["title_display"])} · {domain}</a></p>')


def criteria_page(newest: dict, items: list[dict], url_path: str, names: dict | None = None,
                  related: list[tuple[str, str]] = (), siblings: list[tuple[str, str]] = (),
                  heading: str | None = None, class_label: str | None = None, *,
                  coverage_members: dict | None = None, notice_paths: dict | None = None, collected: str = "",
                  newest_notices: dict | None = None) -> str:
    title = newest["title"]
    series = newest.get("series")
    members = coverage_members or {}
    def member_for(record):
        return notice_member(record) if record.get("series") == "hira_onc" else revision_member(record, members)

    edition_members = [member_for(record) for record in items]
    fragments = [revision_fragment(record, member) for record, member in zip(items, edition_members, strict=True)]
    chain = {member["ledger_revision_id"]: index for index, member in enumerate(edition_members)
             if member and member.get("ledger_revision_id")}

    layout = coverage_members is not None
    current = member_for(newest)
    succession_links = [(relation, member[relation]) for member in map(member_for, items) if member is not None
                        for relation in ("predecessor", "successor") if relation in member] if layout else []
    if current is not None and series == "mohw_benefit":
        heading = f'{current["title_display"]} · {newest["series_label"]}'
    heading = heading or page_heading(title_head(title) or title, names)
    description = page_description(items, names)
    crumb = html_escape(class_label or newest["class_header"] or "[" + newest["class_no"] + "]")
    site_name = "급여기준 변경 이력 검색" if series else SITE_NAME
    coverage_link = " data-coverage-link" if coverage_members is not None else ""
    if series:
        crumb = f'<a href="../#{series}"{coverage_link}>{html_escape(newest["series_label"])}</a>'
        if newest["class_header"]:
            crumb += f' › {html_escape(newest["class_header"])}'
    canonical = SITE_URL + url_path
    modified = iso_date(max(record["notice_date"] for record in items))
    graph = [
        {"@type": "WebPage", "@id": canonical, "url": canonical, "name": heading, "description": description,
         "inLanguage": "ko", "isPartOf": {"@id": SITE_URL + "#website"},
         **({"dateModified": modified} if modified else {})},
        {"@type": "BreadcrumbList", "itemListElement": [
            {"@type": "ListItem", "position": 1, "name": site_name, "item": SITE_URL},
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
        icon_links("../"),
        *social_meta(heading, description, canonical, "article"),
        f'<link rel="canonical" href="{html_escape(canonical)}">',
        json_ld({"@context": "https://schema.org", "@graph": graph}),
        f"<style>{compact_css('site.css')}{compact_css('criterion.css')}</style>"
        + (coverage_style() if layout else "") + "</head><body>",
        f'<nav class="crumbs meta"><a href="../"{coverage_link}>{site_name}</a> › '
        f'{crumb}</nav>',
        f"<main><h1>{html_escape(title)}</h1>",
    ]
    if current is not None and series == "mohw_benefit":
        parts.append('<p class="meta"><a href="../coverage/index.html" data-coverage-link>수록 범위</a></p>'
                     + date_control(collected=collected))
    elif layout:
        parts.append(date_control(collected=collected))
    if layout:
        sections = [("criterion-current", "기준")]
        if len(items) > 1:
            sections.append(("criterion-history", "개정 이력"))
        if names or related:
            sections.append(("criterion-related", related_heading(names, related)))
        if siblings:
            sections.append(("criterion-siblings", "같은 분류의 급여기준"))
        long_page = len(items) > 1 or sum(len(row["body"]) for row in items) >= 600 or len(sections) > 2
        parts.append('<div class="criterion-layout">')
        if len(sections) > 1 and long_page:
            links = "".join(f'<li><a href="#{key}">{label}</a></li>' for key, label in sections)
            parts.append(f'<nav class="criterion-jump" aria-label="구역 바로가기"><ul>{links}</ul></nav>')
        parts.append('<div class="criterion-sections"><section id="criterion-current">'
                     '<h2 tabindex="-1">기준</h2><p id="criterion-date-status" class="meta" role="status" hidden></p>')
        parts.extend(succession_markup(link) for link in succession_links)
    if not layout and series and len(items) > 1:
        revisions = "".join(
            f'<li><a href="#{fragment}">{revision_date(record)}</a></li>'
            for fragment, record in zip(fragments, items, strict=True)
        )
        parts.append(f'<details class="catalog"><summary>시행일별 이력 {len(items)}건</summary><ul>{revisions}</ul></details>')
    context = []
    if not series and not layout:
        label = "기준 1건 수록" if len(items) == 1 and newest.get("hira_url") else f"개정 이력 {len(items)}건"
        context.append(f'<p class="meta">{label}</p>')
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
    any_diffs = False
    for number, record in enumerate(items, 1):
        member = member_for(record)
        date = (member["valid_from"] if member and member["kind"] != "snapshot" and series != "hira_onc" else record["effective_date"]) or ""
        hira = bool(record.get("hira_url"))
        notice_url, source_label = record_source(record)
        source = (f'<a href="{html_escape(notice_url)}" target="_blank" rel="noopener">{html_escape(source_label)}</a>'
                  if notice_url else html_escape(source_label))
        history_html = ""
        if series and record.get("notice_url"):
            board = official_hira_url(record["notice_url"])
            source = (f'<a href="{html_escape(board)}" target="_blank" rel="noopener" data-notice-role="link">'
                      f'{html_escape(notice_heading(record))} 원문 (심평원 게시판)</a>'
                      + (f' · {source}' if record.get("book_pages") else ""))
            steps = "".join(
                f'<li id="{notice_fragment(step)}">{html_escape(line)}{successor_markup(step, notice_paths)} '
                f'<a href="{html_escape(official_hira_url(step["url"]))}" '
                f'target="_blank" rel="noopener">게시판</a></li>'
                for line, step in zip(notice_history_lines(record, iso_date, successor=False), record["notice_history"]))
            history_html = (f'<details class="catalog notice-history"><summary>공고별 이력 '
                            f'{len(record["notice_history"])}건</summary><ul>{steps}</ul></details>') if steps else ""
        revision_id = fragments[number - 1]
        legacy_anchor = f'<span id="revision-{number}"></span>'
        raw_body = record["body"]
        body, has_sections = ("", False) if record.get("link_only") else criterion_body_html(
            record, hira, revision_id, record["title"])
        operative = (f'<pre hidden data-operative-text>\n{html_escape(record["operative_body"])}</pre>'
                     if "operative_body" in record else "")
        incomplete = ' data-operative-incomplete' if record.get("partial") or (member and member.get("partial")) else ""
        diff = ""
        preceding = chain.get(member.get("supersedes")) if chain and member else None
        if not chain and number < len(items):
            preceding = number
        if preceding is not None and not (record.get("link_only") or items[preceding].get("link_only")):
            diff = (f'<details class="revision-diff" data-diff-previous="{fragments[preceding]}">'
                    '<summary>직전 개정과 비교</summary></details>')
            any_diffs = True
        revision_title = (f'<p class="revision-title">{html_escape(record["title"])}</p>'
                          if not layout and record["title"] != title else "")
        back_link = ""
        if has_sections or len(raw_body) >= 600:
            back_link = f'<a href="#{revision_id}">시행일·원문 링크로 돌아가기</a>'
        action = html_escape(record["action"])
        badge = ""
        dated_kind = not hira and date and record["action"] in DATED_KINDS
        if record["action"] and not dated_kind and (not hira or not series and record["action"] != "기준"):
            badge += f'<span class="badge" data-kind="{action}">{action}</span>'
        if member is not None:
            badge += state_markup(member)
        elif layout and notice_member(record):
            badge += state_markup(notice_member(record))
        elif layout:
            badge += '<span class="coverage-state">해당일 확인 불가</span>'
        notice = "" if hira and not series else notice_heading(record)
        stepped = bool(series and record.get("notice_url"))
        role = ' data-notice-role="notice"' if stepped else ""
        notice_html = f'<span class="revision-date"{role}>{html_escape(notice)}</span> ' if notice else ""
        effective = kind_date({**record, "effective_date": date})
        joint = " ·" if notice else ""
        current_note = CURRENT_NOTE if stale_notice(record, member, newest_notices) else ""
        current_scope = " data-current-scope" if current_note else ""
        date_role = ' data-notice-role="date"' if stepped else ""
        scope = " data-notice-scope" if stepped else ""
        evidence = series_evidence(record, iso_date) if series else []
        attachment = (f'<p class="meta">{html_escape(attachment_label(record))}</p>'
                      if record.get("attachment_name") else "")
        attribution = record.get("attribution")
        credit_html = ""
        if attribution and series:
            credit_url = html_escape(official_hira_url(attribution["url"]))
            credit = html_escape(attribution["credit"])
            terms = f' · {html_escape(attribution["terms"])}' if attribution["terms"] else ""
            credit_html = f'<p class="meta hira-credit"><a href="{credit_url}">{credit}</a>{terms}</p>'
        evidence_html = f'<p class="meta">{" · ".join(evidence)}</p>' if evidence else ""
        recent = (f'<span>최근 개정 {html_escape(iso_date(newest["effective_date"]))} 시행</span>'
                  if number == 1 and record is not newest else "")
        heading_html = (
            f'<h2 id="{revision_id}" tabindex="-1">{legacy_anchor}<span class="revision-date"{date_role}>{html_escape(effective)}</span>{joint} '
            f'{notice_html}<span class="revision-badges">{badge}</span>{recent}</h2>'
        )
        if layout:
            evidence_badge = ' · 종료일 미확인' if record.get("end_unknown") else ""
            edition_title = (f'<span class="edition-title">{html_escape(record["title"])}</span>'
                             if len(items) > 1 else "")
            heading_html = (
                f'<h3 id="{revision_id}" tabindex="-1">{legacy_anchor}{edition_title}'
                f'<span class="edition-date"><span{date_role}>{html_escape(effective)}</span>{evidence_badge}{joint} '
                f'{notice_html}</span>'
                f'<span class="revision-badges">{badge}</span>{recent}</h3>'
            )
            if number == 2:
                parts.append('</section><section id="criterion-history"><h2 tabindex="-1">개정 이력</h2>')
            opened = " open" if number == 1 else ""
            parts.append(f'<details class="criterion-edition"{scope}{current_scope} data-criterion-edition{opened}>'
                         f'<summary>{heading_html}</summary>')
            heading_html = ""
        parts.append(
            f'<article{scope}{"" if layout else current_scope} data-title="{html_escape(record["title"])}" data-date="{html_escape(date)}" '
            f'data-notice="{html_escape(record["notice_number"])}" data-url="{html_escape(notice_url)}"{incomplete}>'
            f"{heading_html}"
            f'{revision_title}<p class="meta">{source}{current_note}</p>{attachment}{credit_html}{evidence_html}{history_html}'
            f'{diff}{operative}{body}{back_link}</article>'
        )
        if layout:
            parts.append("</details>")
        if number == 1 and related:
            links = ", ".join(f'<a href="{path}">{html_escape(label)}</a>' for label, path in related)
            general = f'<p class="meta general-principles">함께 적용되는 일반원칙: {links}</p>'
            (context if layout else parts).append(general)
    if layout:
        parts.append("</section>")
    if layout and context:
        parts.append(f'<section id="criterion-related"><h2 tabindex="-1">{related_heading(names, related)}</h2>')
    if context:
        parts.append('<div class="criterion-context">' + "".join(context) + '</div>')
        if layout:
            parts.append("</section>")
    if siblings:
        links = "".join(f'<li><a href="{path}">{html_escape(label)}</a></li>' for label, path in siblings)
        sibling_id = ' id="criterion-siblings"' if layout else ""
        focusable = ' tabindex="-1"' if layout else ""
        parts.append(f'<section class="siblings"{sibling_id}><h2{focusable}>같은 분류의 급여기준</h2>'
                     f'<ul>{links}</ul></section>')
    if layout:
        parts.append("</div></div>")
    parts.append("</main>\n<footer>" + FOOTER_LABEL_PLACEHOLDER + '<a href="'
                 + REPO_URL + '">데이터 수집·검증 과정 보기</a></footer>')
    if any('class="notice-table"' in part for part in parts):
        parts.append(f'<script>{(ASSETS / "table-view.js").read_text(encoding="utf-8")}'
                     'for(const article of document.querySelectorAll("article[data-title]")){'
                     'const {title,date,notice,url}=article.dataset;'
                     'for(const table of article.querySelectorAll(".notice-table"))'
                     'NoticeTables.detail(table,{title,effective_date:date,notice_number:notice,url});'
                     '}</script>')
    if layout:
        parts.append(date_script())
        parts.append(f'<script>{(ASSETS / "criterion-layout.js").read_text(encoding="utf-8")}</script>')
        if succession_links:
            parts.append(f'<script>{(ASSETS / "criterion-succession.js").read_text(encoding="utf-8")}</script>')
    if any_diffs:
        parts.append('<script>' + '\n'.join((ASSETS / file).read_text(encoding="utf-8")
                                             for file in ("revision-diff-core.js", "revision-diff.js")) + '</script>')
    parts.append("</body></html>")
    return chr(10).join(parts)


def source_name(record: dict) -> str:
    if record.get("series") in BOOK_SOURCES:
        return BOOK_SOURCES[record["series"]]
    return "심평원 보험인정기준" if record.get("hira_url") else "보건복지부 고시"


def record_source(record: dict) -> tuple[str, str]:
    hira = bool(record.get("hira_url"))
    if record.get("series"):
        url = official_hira_url(record["source_url"]) if hira else record["source_url"]
        return url, (f'{book_page_label(record)} · 심평원 PDF 원문' if record.get("book_pages")
                     else "심평원 공고 원문" if hira else "보건복지부 보험급여 고시 원문")
    if hira:
        return (official_hira_url(record["hira_url"]),
                record.get("attribution", {}).get("credit", "건강보험심사평가원 보험인정기준"))
    return "https://www.law.go.kr/LSW/admRulLsInfoP.do?admRulSeq=" + quote(str(record["sequence"])), "보건복지부 고시 원문"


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


def criterion_catalog(groups: list[list[dict]], class_headings: dict[str, str]) -> list[dict]:
    slugs = page_slugs([items[0]["identity"] for items in groups])
    headings = {**class_headings, "일반원칙": "일반원칙"}
    return [{
        "identity": items[0]["identity"],
        "title": items[0]["title"],
        "path": f"criteria/{quote(slugs[items[0]['identity']])}.html",
        "class_no": items[0]["class_no"],
        "class_header": headings.get(items[0]["class_no"], f'[{items[0]["class_no"]}]'),
        "lastmod": iso_date(max(record["notice_date"] for record in items)),
        **({"series": items[0]["series"], "class_header": items[0]["class_header"]}
           if items[0].get("series") else {}),
    } for items in groups]


def criterion_history(groups, catalog):
    pages = {entry["identity"]: entry["path"] for entry in catalog}
    revisions = {record["sequence"].rsplit(":", 1)[-1]: f"{pages[record['identity']]}#{revision_fragment(record)}"
                 for group in groups for record in group}
    return pages, revisions


def criterion_pages(groups, entries, footer_label, names, coverage_members, collected="", newest_notices=None):
    titles = unique_titles([items for items in groups if not items[0].get("series")], names)
    by_class: dict[str, list[dict]] = collections.defaultdict(list)
    for entry in entries:
        by_class[entry["class_no"]].append(entry)
    general = by_class.get("일반원칙", [])
    own = lambda other: other["path"].removeprefix("criteria/")
    paths = {entry["identity"]: own(entry) for entry in entries if entry.get("series")}
    for items, entry in zip(groups, entries):
        newest = items[0]
        # A criterion cites the general principles it depends on as '[일반원칙] 이름'.
        body = " ".join(newest["body"].split())
        related = [(other["title"], own(other)) for other in general
                   if not entry.get("series") and other is not entry and f"{GENERAL_CLASS} {' '.join(other['title'].split())}" in body]
        siblings = [(other["title"], own(other)) for other in by_class[entry["class_no"]]
                    if not entry.get("series") and entry["class_no"] != "미상" and other is not entry]
        page = criteria_page(newest, items, entry["path"], names.get(entry["identity"]), related, siblings,
                             (f'{entry["title"]} · {newest["series_label"]}' if entry.get("series")
                              else titles[entry["identity"]]), entry["class_header"], coverage_members=coverage_members,
                             notice_paths=paths, collected=collected, newest_notices=newest_notices)
        yield unquote(entry["path"]), page.replace(FOOTER_LABEL_PLACEHOLDER, footer_label) + "\n"
