from calendar import monthrange
from collections import defaultdict
from html import escape
from urllib.parse import urlencode
from xml.etree.ElementTree import Element, SubElement, tostring

from drug_criteria.contracts.coverage_dates import member_state, notice_fragment, parse_date, revision_fragment, revision_member, serialize_date
from drug_criteria.contracts.site_series import WORDING_STEPS, notice_member
from drug_criteria.search.names import iso_date
from drug_criteria.site.assets import compact_css, icon_links
from drug_criteria.site.urls import SITE_URL


PAGE = "changes/index.html"
FEED = "changes/atom.xml"
TITLE = "월별 급여기준 변경"


def revision_changes(groups, catalog, members, as_of):
    changes = []
    for editions, entry in zip(groups, catalog, strict=True):
        for row in editions:
            if row.get("series") == "hira_onc":
                changes.extend(oncology_changes(row, entry["path"], as_of))
                continue
            member = revision_member(row, members)
            if not member or not member["valid_from"] or member["valid_from"] > as_of:
                continue
            start = member["valid_from"]
            if (member["kind"] == "deletion" or member["kind"] == "operative"
                    and member_state(member, start) == "시행 중"):
                changes.append((start, row.get("series_label", "약제"), member.get("title_display", row["title"]),
                                member.get("action", row["action"]), member["official_url"],
                                member.get("notice_number", row["notice_number"]),
                                f'{entry["path"]}#{revision_fragment(row, member)}'))
    return sorted(set(changes), reverse=True)


def oncology_changes(row, path, as_of):
    member = notice_member(row)
    if not row.get("link_only") or member is None:
        return
    for step in row.get("notice_history", ()):
        start, kind = step["effective_date"], step["kind"]
        if kind not in WORDING_STEPS or start > as_of:
            continue
        expected = "종료" if kind == "삭제" else "시행 중"
        if member_state(member, start) == expected:
            yield (start, row["series_label"], row["title"], kind, step["url"], step["notice"],
                   f'{path}#{notice_fragment(step)}')


def change_page(changes):
    months = defaultdict(list)
    for day, series, title, action, notice_url, notice, path in changes:
        date = iso_date(day)
        authority = "공고" if series.startswith("HIRA") else "고시"
        notice_label = f"{authority} 제{notice}호 원문" if notice else f"{authority} 원문"
        months[day[:6]].append(
            f'<li><time datetime="{date}">{date}</time> · {escape(series)} · '
            f'<a href="../{escape(path)}">{escape(title)}</a> · {escape(action)} · '
            f'<a href="{escape(notice_url)}">{escape(notice_label)}</a></li>'
        )
    years = defaultdict(list)
    for month, items in months.items():
        years[month[:4]].append(f'<section><h2>{month[:4]}년 {int(month[4:])}월</h2><ul>{"".join(items)}</ul></section>')
    navigation = " · ".join(f'<a href="#{year}">{year}년</a>' for year in years)
    sections = "".join(f'<div id="{year}">{"".join(items)}</div>' for year, items in years.items())
    return (
        '<!doctype html><html lang="ko"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        f'<title>{TITLE}</title>{icon_links("../")}<link rel="canonical" href="{SITE_URL}{PAGE}">'
        f'<link rel="alternate" type="application/atom+xml" title="{TITLE}" href="atom.xml">'
        f'<style>{compact_css("site.css")}</style></head><body>'
        '<nav><a href="../">급여기준 검색</a> · <a href="atom.xml">Atom 피드</a></nav>'
        f'<main><h1>{TITLE}</h1><p>시행일과 고시 원문을 확인한 변경 이력입니다.</p>'
        + (f'<nav aria-label="연도별 바로가기">{navigation}</nav>{sections}' if sections else '<p>수록된 변경 이력이 없습니다.</p>')
        + '</main></body></html>\n'
    ).encode()


def atom_feed(changes, as_of):
    def timestamp(day):
        return f"{iso_date(day)}T00:00:00+09:00"

    build_day = parse_date(as_of)
    previous_year = max(build_day.year - 1, 1)
    cutoff_day = min(build_day.day, monthrange(previous_year, build_day.month)[1])
    cutoff = serialize_date(build_day.replace(year=previous_year, day=cutoff_day))
    recent = [change for change in changes if cutoff <= change[0] <= as_of][:300]
    feed = Element("feed", {"xmlns": "http://www.w3.org/2005/Atom", "xml:lang": "ko"})
    SubElement(feed, "id").text = SITE_URL + FEED
    SubElement(feed, "title").text = TITLE
    SubElement(feed, "updated").text = timestamp(recent[0][0] if recent else as_of)
    SubElement(SubElement(feed, "author"), "name").text = "급여기준 변경 이력 검색"
    SubElement(feed, "link", rel="self", href=SITE_URL + FEED)
    SubElement(feed, "link", rel="alternate", href=SITE_URL + PAGE)
    for day, series, title, action, notice_url, notice, path in recent:
        entry = SubElement(feed, "entry")
        query = urlencode({"date": day, "notice": notice_url})
        SubElement(entry, "id").text = f"{SITE_URL}{path.split('#', 1)[0]}?{query}"
        SubElement(entry, "title").text = f"{title} · {action}"
        SubElement(entry, "updated").text = timestamp(day)
        SubElement(entry, "link", rel="alternate", href=SITE_URL + path)
        SubElement(entry, "link", rel="related", href=notice_url)
        date_label = "삭제" if action == "삭제" else "시행"
        SubElement(entry, "summary").text = f"{iso_date(day)} {date_label} · {series} · {notice or '고시 원문'}"
    return tostring(feed, encoding="utf-8", xml_declaration=True) + b"\n"
