import re
import unicodedata
from collections import defaultdict

from drug_criteria.search.drug_targets import target_names
from drug_criteria.search.names import brand_name
from drug_criteria.search.product_identity import product_label
from drug_criteria.search.products import reduced_form
from drug_criteria.search.query_shape import compact_name, product_base

LATIN = re.compile(r"[a-z]")
HANGUL = re.compile(r"[가-힣]")
MIN_LATIN = 4
MIN_HANGUL = 3
MAX_BODY_TARGETS = 10
PUBLISHED_FIELDS = ("id", "number", "category", "title", "department", "posted", "url")


def normalized(text):
    return " ".join(unicodedata.normalize("NFKC", text).casefold().split())


def brand_keys(name):
    brand = compact_name(brand_name(product_label(name)))
    return {key for key in (brand, product_base(brand), reduced_form(brand))
            if HANGUL.search(key) and not LATIN.search(key) and len(key) >= MIN_HANGUL}


def name_index(targets, products, permits):
    found = defaultdict(set)
    for identifier, target in targets.items():
        names = set() if target["parts"] else target_names(identifier, target)
        for name in names:
            key = normalized(name)
            if LATIN.search(key) and not HANGUL.search(key) and len(key) >= MIN_LATIN:
                found[key].add(identifier)
            elif HANGUL.search(key) and not LATIN.search(key) and len(key := key.replace(" ", "")) >= MIN_HANGUL:
                found[key].add(identifier)
        labels = [products[code]["name"] for code in target["products"] if code in products]
        labels += [permits[seq]["item_name"] for seq in target["permits"] if seq in permits]
        for label in labels:
            for key in brand_keys(label):
                found[key].add(identifier)
    return {key: next(iter(values)) for key, values in found.items() if len(values) == 1}


def pattern(names):
    latin = sorted((key for key in names if LATIN.search(key)), key=lambda key: (-len(key), key))
    hangul = sorted((key for key in names if not LATIN.search(key)), key=lambda key: (-len(key), key))
    parts = []
    if latin:
        parts.append(r"(?<![a-z0-9-])(?:" + "|".join(map(re.escape, latin)) + r")(?![a-z0-9-])")
    if hangul:
        parts.append(r"(?<![가-힣])(?:" + "|".join(map(re.escape, hangul)) + ")")
    return re.compile("|".join(parts)) if parts else None


def mentioned(text, names, compiled):
    if compiled is None or not text:
        return set()
    return {names[match[0]] for match in compiled.finditer(normalized(text))}


def faq_links(posts, targets, products, permits):
    names = name_index(targets, products, permits)
    compiled = pattern(names)
    attached = defaultdict(list)
    for post in posts:
        basis, found = "title", mentioned(post["title"], names, compiled)
        if not found:
            basis, found = "body", mentioned(post.get("body", ""), names, compiled)
            if len(found) > MAX_BODY_TARGETS:
                found = set()
        row = {field: post[field] for field in PUBLISHED_FIELDS} | {"basis": basis}
        for identifier in found:
            attached[identifier].append(row)
    return {identifier: sorted(rows, key=lambda row: (row["posted"], int(row["id"])), reverse=True)
            for identifier, rows in attached.items()}
