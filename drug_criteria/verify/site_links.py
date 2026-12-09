import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from html import unescape
from html.parser import HTMLParser
from urllib.parse import unquote, urlsplit


TARGETS_PREFIX = "targets/"
LINK_ATTRIBUTES = frozenset({"href", "src"})
TOP_FRAGMENTS = frozenset({"", "top"})
SERIES_ONLY_TITLE = "항암요법"
TARGET_ROW = re.compile(r"<li (?:data-target-row|data-candidate-row)[^>]*>(.*?)<p class=\"meta", re.S)
TAG = re.compile(r"<[^>]+>")


@dataclass(frozen=True)
class LinkProblem:
    page: str
    link: str
    reason: str

    def message(self) -> str:
        return f"{self.reason}: {self.page} → {self.link}"


@dataclass(frozen=True)
class LinkReport:
    pages: int
    links: int
    problems: tuple[LinkProblem, ...]


class _PageScanner(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.links: list[str] = []
        self.anchors: set[str] = set()

    def handle_starttag(self, tag, attrs):
        for name, value in attrs:
            if value is None:
                continue
            if name in LINK_ATTRIBUTES:
                self.links.append(value)
            elif name == "id" or (name == "name" and tag == "a"):
                self.anchors.add(value)

    handle_startendtag = handle_starttag


def scan_page(html: str) -> tuple[list[str], set[str]]:
    scanner = _PageScanner()
    scanner.feed(html)
    scanner.close()
    return scanner.links, scanner.anchors


def is_html(path: str) -> bool:
    return path.lower().endswith((".html", ".htm"))


def _normalize(segments: list[str]) -> list[str] | None:
    resolved: list[str] = []
    for segment in segments:
        if segment in ("", "."):
            continue
        if segment == "..":
            if not resolved:
                return None
            resolved.pop()
        else:
            resolved.append(segment)
    return resolved


def resolve_target(page: str, path: str, files: frozenset[str] | set[str]) -> tuple[str | None, str]:
    decoded = unquote(path)
    if decoded.startswith("/"):
        segments = decoded.split("/")
    else:
        segments = page.split("/")[:-1] + decoded.split("/")
    resolved = _normalize(segments)
    if resolved is None:
        return None, "사이트 밖을 가리키는 링크입니다"
    joined = "/".join(resolved)
    directory = decoded.endswith("/") or decoded.endswith("/.") or decoded.endswith("/..") or decoded in (".", "..")
    candidates = [f"{joined}/index.html" if joined else "index.html"] if directory else [joined, f"{joined}/index.html"]
    for candidate in candidates:
        if candidate in files:
            return candidate, ""
    return None, "링크 대상 파일이 없습니다"


def check_links(pages: Mapping[str, str], files: frozenset[str] | set[str],
                load: Callable[[str], str]) -> LinkReport:
    anchors: dict[str, set[str]] = {}
    scanned: dict[str, list[str]] = {}
    for page, html in pages.items():
        links, ids = scan_page(html)
        scanned[page] = links
        anchors[page] = ids

    def anchors_of(path: str) -> set[str]:
        if path not in anchors:
            anchors[path] = scan_page(load(path))[1]
        return anchors[path]

    problems: list[LinkProblem] = []
    checked = 0
    for page in sorted(scanned):
        for link in scanned[page]:
            parts = urlsplit(link.strip())
            if parts.scheme or parts.netloc:
                continue
            if not parts.path and not parts.fragment:
                continue
            checked += 1
            if parts.path:
                target, reason = resolve_target(page, parts.path, files)
                if target is None:
                    problems.append(LinkProblem(page, link, reason))
                    continue
            else:
                target = page
            fragment = unquote(parts.fragment)
            if fragment.lower() in TOP_FRAGMENTS or not is_html(target):
                continue
            if fragment not in anchors_of(target):
                problems.append(LinkProblem(page, link, f"링크 앵커가 없습니다 ({target})"))
    return LinkReport(pages=len(scanned), links=checked, problems=tuple(problems))


def bare_regimen_rows(pages: Mapping[str, str]) -> dict[str, int]:
    found = {}
    for path, text in pages.items():
        count = sum(unescape(TAG.sub("", row)).strip() == SERIES_ONLY_TITLE for row in TARGET_ROW.findall(text))
        if count:
            found[path] = count
    return found
