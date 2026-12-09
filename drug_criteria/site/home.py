from __future__ import annotations

import collections
import json
from hashlib import sha256
from html import escape as html_escape

from drug_criteria.contracts.hira_products import PRODUCT_INDEX_FILE, SOURCE_CREDIT, SOURCE_PAGE
from drug_criteria.search.drug_targets import TARGET_INDEX
from drug_criteria.contracts.criteria_constants import ACTION_LABELS, FORM_SUFFIX, ROLE_ORDER
from drug_criteria.contracts.site_series import SERIES_LABELS
from drug_criteria.search.names import PRODUCT_STRIPPED, iso_date, title_head
from drug_criteria.site.assets import ASSETS, compact_css, icon_links, search_script
from drug_criteria.site.coverage import benefit_catalog, coverage_style, date_control, date_script, scope_markup
from drug_criteria.site.metadata import FOOTER_LABEL_PLACEHOLDER, json_ld, latest_effective_date, social_meta
from drug_criteria.site.urls import DB_DOWNLOAD_URL, SITE_NAME, SITE_URL


HTML = r'''<!doctype html>
<html lang="ko"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>__MAIN_TITLE__ - 건강보험 급여기준·식약처 허가사항 조회</title>
__HEAD_META__
<style>
__BASE_CSS__
__SEARCH_CSS__
</style>__COVERAGE_STYLE__</head><body>
<h1>__MAIN_TITLE__</h1>
<div class="bar"><div class="bar-input" role="search" aria-label="급여기준 검색"><input id="q" type="search" autocomplete="off" placeholder="__PLACEHOLDER__" aria-label="검색어" aria-describedby="search-scope query-help" enterkeyhint="search"></div>__SCOPE__<p id="query-help">검색어의 시행일 형식 <span>YYYY-MM-DD</span></p>__DATE_CONTROL__<nav class="result-navigation" aria-label="검색 결과 바로가기"><p id="result-counts" role="status"></p></nav></div>
__INTRO__
<div id="search-recovery" aria-live="polite"></div>
<main><div id="status" class="meta" aria-live="polite"><p>급여기준 검색 자료를 불러오는 중…</p></div>
<section id="search-filters" aria-label="검색 결과 필터" hidden></section>
<div id="results"></div><div id="section-recovery"></div></main>
<aside id="search-resources">__DRUG_CATALOG____SERIES_CATALOG____HIRA_PRODUCT_SOURCE__<p id="catalog-stats" class="meta"></p></aside>
<footer>__FOOTER_LABEL__<a href="https://github.com/RxCodeLab/korea-reimbursement-criteria">데이터 수집·검증 과정 보기</a>__CHANGE_LINKS__</footer>
__COVERAGE_SCRIPT__<script>
__SEARCH_JS__
</script></body></html>'''


def class_sort_key(class_no: str) -> tuple:
    return (0, 0) if not class_no.isdigit() else (1, int(class_no))


def static_drug_list(catalog: list[dict], *, label: str = "전체 수록 기준 목록", coverage: bool = False) -> str:
    """Static list of criteria pages grouped by class, so crawlers can reach them without JS."""
    if not catalog:
        return ""
    by_class: dict[str, list[dict]] = collections.defaultdict(list)
    link_attribute = " data-coverage-link" if coverage else ""
    for entry in catalog:
        by_class[entry["class_no"]].append(entry)
    sections = "".join(
        f'<h3>{html_escape(by_class[class_no][0]["class_header"])}</h3><ul>'
        + "".join(f'<li><a href="{entry["path"]}"{link_attribute}>{html_escape(entry["title"])}</a></li>'
                  for entry in by_class[class_no])
        + "</ul>"
        for class_no in sorted(by_class, key=class_sort_key)
    )
    return (f'<details class="catalog"><summary><h2>{label} {len(catalog):,}개</h2></summary>'
            f"{sections}</details>")


def series_catalog(catalog: list[dict], notes: dict[str, dict], benefit_members: list[dict] | None = None) -> str:
    sections = []
    link_attribute = " data-coverage-link" if benefit_members is not None else ""
    for series, label in SERIES_LABELS.items():
        if series not in notes:
            continue
        if series == "mohw_benefit" and benefit_members is not None:
            sections.append(benefit_catalog(benefit_members))
            continue
        entries = [entry for entry in catalog if entry.get("series") == series]
        count = notes[series]
        links = "".join(
            f'<li><a href="{entry["path"]}"{link_attribute}>{html_escape(entry["title"])}</a>'
            + (f' <span class="meta">{html_escape(entry["class_header"])}</span>' if entry["class_header"] else "")
            + '</li>'
            for entry in entries
        )
        sections.append(
            f'<details class="catalog" id="{series}"><summary><h2>{label} {len(entries):,}개</h2></summary>'
            f'<p class="meta">수집 원장 집계 · 미배치 {count["unplaced"]:,}건 · 미분류 {count["unclassified"]:,}건 · '
            f'시행일 미상 {count["start_unknown"]:,}건 · 종료일 미확인 {count["end_unknown"]:,}건 · '
            f'일부만 확인 {count["partial"]:,}건 · 검토에만 사용 {count.get("review_only", 0):,}건</p>'
            + (f'<p class="meta">공개 책자 · 책자 미배치 {count.get("book_unplaced", 0):,}건 · 수록 후 종료일 미확인 {count["published_end_unknown"]:,}건</p>'
               if series.startswith("hira_") else "")
            + f'<ul>{links}</ul></details>'
        )
    return "".join(sections)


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


INDEX_DESCRIPTION = ("건강보험 급여기준이 언제 어떻게 바뀌었는지 시행일별로 찾아봅니다. "
                     "보건복지부 고시(약제·보험급여)와 심평원 항암요법·심사지침을 성분명, 제품명, 보험코드, 고시번호로 검색하고 "
                     "진료일에 시행 중이던 기준과 직전 개정과의 차이를 볼 수 있습니다. "
                     "식약처 허가 효능·효과와 심평원 약가기준 품목 정보도 함께 보여 줍니다.")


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
        icon_links(""),
        *social_meta(SITE_NAME, INDEX_DESCRIPTION, SITE_URL, "website"),
        f'<link rel="canonical" href="{SITE_URL}">',
        json_ld({"@context": "https://schema.org", "@graph": [website, dataset]}),
    ])


def render_index_page(catalog: list[dict], footer_label: str, documents: list[dict] | None = None,
                      latest_notice: str = "", mfds_build: str = "", *, product_suffixes: tuple[str, ...] = PRODUCT_STRIPPED,
                      lookup_bytes: bytes | None = None, series_notes: dict[str, dict] | None = None,
                      coverage: dict | None = None, coverage_bytes: bytes | None = None, product_digest: str = "",
                      target_digest: str = "", collected: str = "", newest_notices: dict | None = None) -> str:
    notes = series_notes or {}
    role_ranks = {role: rank for rank, role in enumerate(ROLE_ORDER)}
    head = index_head(latest_notice)
    scope = ('<p id="search-scope">보건복지부 고시·심평원 보험인정기준과 식약처 허가사항을 찾습니다. '
             '심평원 책자 기준은 제목·분류·날짜로 찾습니다.</p>')
    if coverage is not None:
        digest = sha256(coverage_bytes).hexdigest()
        head += f'\n<meta name="coverage-phase1" content="coverage/phase1.json" data-sha256="{digest}">'
        scope = scope_markup(coverage)
    head += '\n<link rel="alternate" type="application/atom+xml" title="월별 급여기준 변경" href="changes/atom.xml">'
    if lookup_bytes is not None:
        digest = sha256(lookup_bytes).hexdigest()
        head += f'\n<meta name="search-lookup" content="search-lookup.json" data-sha256="{digest}">'
    if product_digest:
        head += f'\n<meta name="search-products" content="{PRODUCT_INDEX_FILE}" data-sha256="{product_digest}">'
    if target_digest:
        head += f'\n<meta name="search-targets" content="{TARGET_INDEX}" data-sha256="{target_digest}">'
    if newest_notices:
        head += f'\n<meta name="newest-notices" content="{html_escape(json.dumps(newest_notices, separators=(",", ":")))}">'
    return (
        HTML.replace("__HEAD_META__", head)
        .replace("__SCOPE__", scope)
        .replace("__HIRA_PRODUCT_SOURCE__", (f'<p class="meta">약가기준 출처 <a href="{SOURCE_PAGE}">'
                                             f'{SOURCE_CREDIT}</a></p>') if product_digest else "")
        .replace("__DATE_CONTROL__", date_control(search=True, collected=collected) if coverage is not None else "")
        .replace("__COVERAGE_STYLE__", coverage_style() if coverage is not None else "")
        .replace("__COVERAGE_SCRIPT__", date_script() if coverage is not None else "")
        .replace("__MAIN_TITLE__", "급여기준 변경 이력 검색" if notes else SITE_NAME)
        .replace("__PLACEHOLDER__", "약 이름·보험코드·고시번호·시행일" if notes else "성분명·제품명·시행일")
        .replace("__BASE_CSS__", compact_css("site.css"))
        .replace("__SEARCH_CSS__", (ASSETS / "search.css").read_text(encoding="utf-8").rstrip("\n"))
        .replace("__INTRO__", intro_html(documents or []))
        .replace("__SEARCH_JS__", search_script())
        .replace("__ACTION_LABELS__", json.dumps(ACTION_LABELS, ensure_ascii=False, separators=(",", ":")))
        .replace("__ROLE_RANKS__", json.dumps(role_ranks, ensure_ascii=False, separators=(",", ":")))
        .replace("__MFDS_BUILD__", json.dumps(mfds_build))
        .replace("__PRODUCT_SUFFIXES__", json.dumps(product_suffixes, ensure_ascii=False, separators=(",", ":")))
        .replace(FOOTER_LABEL_PLACEHOLDER, footer_label)
        .replace("__CHANGE_LINKS__", ' · <a href="changes/index.html" data-coverage-link>월별 급여기준 변경</a>'
                 ' · <a href="changes/atom.xml">Atom 피드</a>')
        .replace("__DRUG_CATALOG__", static_drug_list([entry for entry in catalog if not entry.get("series")],
                                                     label="약제 기준 목록" if notes else "전체 수록 기준 목록",
                                                     coverage=coverage is not None))
        .replace("__SERIES_CATALOG__", series_catalog(catalog, notes, coverage["benefit_members"] if coverage is not None else None))
    )
