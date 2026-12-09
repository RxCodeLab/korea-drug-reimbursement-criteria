import json
import re
from hashlib import blake2b
from html import unescape
from itertools import chain
from unicodedata import normalize

from drug_criteria.contracts.lookup_scoring import unpack_terms
from drug_criteria.contracts.table_records import walk_tables


SHINGLE_LENGTH = 48
SHINGLE_STEP = 8
PREFIX_LENGTH = 6
NON_TEXT = re.compile(r"[\W_]+")
JSON_STRING = re.compile(r'"(?:[^"\\]|\\.)*"')
MARKUP = re.compile(r"""<!--.*?-->|</?([A-Za-z][\w:-]*)(?:"[^"]*"|'[^']*'|[^'"<>])*>""", re.DOTALL)
ATTRIBUTE = re.compile(r"""\s+[^\s=/>]+(?:\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s"'=<>]+)))?""")
INLINE_TAGS = {"a", "abbr", "b", "br", "em", "i", "mark", "s", "small", "span", "strong", "sub", "sup", "u", "wbr"}
JS_ESCAPE = re.compile(r"\\(?:u\{([0-9a-fA-F]{1,6})\}|u([0-9a-fA-F]{4})|x([0-9a-fA-F]{2}))")
BINARY_SUFFIXES = {".bin", ".ico", ".onnx", ".png", ".wasm"}


def normalized(text):
    return NON_TEXT.sub("", normalize("NFKC", text).casefold())


def fingerprint(shingle):
    return blake2b(shingle.encode(), digest_size=16).digest()


def matching_shingles(text, prefixes, fingerprints):
    for offset in range(len(text) - SHINGLE_LENGTH + 1):
        if text[offset:offset + PREFIX_LENGTH] in prefixes:
            digest = fingerprint(text[offset:offset + SHINGLE_LENGTH])
            if digest in fingerprints:
                yield offset, digest


def source_texts(documents):
    for document in documents:
        for entry in document["entries"]:
            for field in ("title", "body", "source_body", "class_header", "aliases"):
                if text := entry.get(field):
                    yield text
            for table in walk_tables(entry.get("tables", ())):
                cells = [cell.get("text", "") for cell in table.get("cells", ())]
                yield from cells
                yield " ".join(cells)


def record_texts(value):
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for item in value.values():
            yield from record_texts(item)
    elif isinstance(value, (list, tuple)):
        for item in value:
            yield from record_texts(item)


class BookText:
    def __init__(self):
        self.fingerprints = set()
        self.prefixes = set()

    def add(self, text):
        text = normalized(text)
        last = len(text) - SHINGLE_LENGTH
        if last < 0:
            return
        for offset in range(0, last + 1, SHINGLE_STEP):
            self._add_window(text, offset)
        if last % SHINGLE_STEP:
            self._add_window(text, last)

    def add_outside(self, text, known):
        text = normalized(text)
        for name in known:
            if name in text:
                text = text.replace(name, "\0")
        for part in text.split("\0"):
            self.add(part)

    def _add_window(self, text, offset):
        self.prefixes.add(text[offset:offset + PREFIX_LENGTH])
        self.fingerprints.add(fingerprint(text[offset:offset + SHINGLE_LENGTH]))

    def include(self, other):
        self.fingerprints |= other.fingerprints
        self.prefixes |= other.prefixes

    def allow(self, texts):
        for text in texts:
            for _, digest in matching_shingles(normalized(text), self.prefixes, self.fingerprints):
                self.fingerprints.remove(digest)

    def validate(self, root, paths, tolerated=frozenset()):
        found = set()
        if not self.fingerprints:
            return found
        for name in sorted(paths):
            path = root / name
            if path.suffix in BINARY_SUFFIXES:
                continue
            data = path.read_bytes()
            try:
                text = data.decode("utf-8")
            except UnicodeDecodeError as error:
                raise ValueError(f"{name}:{error.start}") from None
            views = text_views(text, path.suffix)
            if name == "search-lookup.json":
                terms = json.loads(text).get("terms")
                if isinstance(terms, list):
                    views = chain(views, ((0, term) for term in unpack_terms(terms)))
            for start, fragment in views:
                for hit in matching_shingles(normalized(fragment), self.prefixes, self.fingerprints):
                    if hit[1] in tolerated:
                        found.add(hit[1])
                        continue
                    offset = start
                    if text.startswith(fragment, start):
                        offset += source_offset(fragment, hit[0])
                    raise ValueError(f"{name}:{offset}")
        return found


def source_offset(text, normalized_offset):
    low, high = 0, len(text)
    while low < high:
        middle = (low + high) // 2
        if len(normalized(text[:middle + 1])) <= normalized_offset:
            low = middle + 1
        else:
            high = middle
    return low


def js_character(match):
    value = int(next(group for group in match.groups() if group is not None), 16)
    return chr(value) if value <= 0x10ffff else match[0]


def markup_views(text):
    start = previous = 0
    parts = []
    opaque_tag = None
    suffix = None
    for match in MARKUP.finditer(text):
        tag = (match[1] or "").lower()
        closing = match[0].startswith("</")
        if opaque_tag and (tag != opaque_tag or not closing):
            continue
        parts.append(text[previous:match.start()])
        previous = match.end()
        if tag not in INLINE_TAGS:
            content = "".join(parts)
            if opaque_tag:
                for offset, fragment in text_views(content, suffix):
                    yield start + offset, fragment
                opaque_tag = None
            else:
                yield start, unescape(content)
            start = previous
            parts.clear()
        if not tag:
            yield match.start() + 4, match[0][4:-3]
        else:
            for attr in ATTRIBUTE.finditer(match[0], match.end(1) - match.start()):
                for group in range(1, 4):
                    if attr[group] is not None:
                        yield match.start() + attr.start(group), unescape(attr[group])
        if tag in {"script", "style"} and not closing:
            opaque_tag = tag
            suffix = ".css" if tag == "style" else ".json" if "application/ld+json" in match[0] else ".js"
    parts.append(text[previous:])
    yield start, unescape("".join(parts))


def text_views(text, suffix):
    if suffix in (".json", ".map"):
        for match in JSON_STRING.finditer(text):
            yield match.start() + 1, json.loads(match[0])
        return
    if suffix in (".html", ".xml", ".svg"):
        yield from markup_views(text)
        return
    yield 0, text
    if suffix in (".js", ".mjs", ".cjs") and JS_ESCAPE.search(text):
        yield 0, JS_ESCAPE.sub(js_character, text)
