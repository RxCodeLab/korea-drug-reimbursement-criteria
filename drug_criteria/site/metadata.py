import json
from html import escape as html_escape

from drug_criteria.search.names import iso_date
from drug_criteria.site.assets import ASSETS, OG_IMAGE
from drug_criteria.site.urls import SITE_URL, SITE_NAME


FOOTER_LABEL_PLACEHOLDER = "__FOOTER_LABEL__"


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


def last_success_label(raw_date: str) -> str:
    if not raw_date:
        return ""
    date = f"{raw_date[:4]}-{raw_date[4:6]}-{raw_date[6:8]}"
    return f'<span class="footer-date">마지막 수집 성공: {html_escape(date)}</span> · '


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


def latest_notice_date(documents: list[dict]) -> str:
    return iso_date(max((str(document["version"].get("발령일자") or "") for document in documents), default=""))


def latest_effective_date(documents: list[dict]) -> str:
    return max((str(document["version"]["시행일자"]) for document in documents), default="")
