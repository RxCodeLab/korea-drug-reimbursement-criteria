import hashlib
import re
import unicodedata
from html import escape as html_escape
from pathlib import Path
from urllib.parse import quote, unquote, urlsplit, urlunsplit


SITE_URL = "https://rxcodelab.github.io/korea-drug-reimbursement-criteria/"
SITE_NAME = "약제 급여기준 변경 이력 검색"
REPO_URL = "https://github.com/RxCodeLab/korea-drug-reimbursement-criteria"
DB_DOWNLOAD_URL = REPO_URL + "/releases/latest/download/criteria.db"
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


def write_page_redirects(catalog: list[dict], redirects: dict[str, str], *, public: Path) -> None:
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
