from __future__ import annotations

import collections
import json
from html import escape as html_escape

from drug_criteria.contracts.criteria_constants import ACTION_LABELS, FORM_SUFFIX, ROLE_ORDER
from drug_criteria.search.names import PRODUCT_STRIPPED, iso_date, title_head
from drug_criteria.site.assets import ASSETS, compact_css, search_script
from drug_criteria.site.metadata import FOOTER_LABEL_PLACEHOLDER, json_ld, latest_effective_date, social_meta
from drug_criteria.site.urls import DB_DOWNLOAD_URL, SITE_NAME, SITE_URL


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


def render_index_page(catalog: list[dict], footer_label: str, documents: list[dict] | None = None,
                      latest_notice: str = "", mfds_build: str = "", *, product_suffixes: tuple[str, ...] = PRODUCT_STRIPPED) -> str:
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
