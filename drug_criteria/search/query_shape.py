import re
import unicodedata

from drug_criteria.contracts.criteria_constants import PUMMYEONG
from drug_criteria.contracts.criterion_codes import code_key


_PRODUCT_FORM_END = re.compile(r"(?:장용코팅정|필름코팅정|구강붕해정|서방정|서방캡슐|연질캡슐|프리필드주|주사액|주사제|캡슐|시럽|과립|점안액|흡입액|주|정)$")
_SEARCH_WHITESPACE = re.compile(r"[\t\n\v\f\r \u00a0\u1680\u2000-\u200a\u2028\u2029\u202f\u205f\u3000\ufeff]+")
_DOSE_NUMBER = r"[0-9]+(?:\.[0-9]+)?"
_DOSE_VECTOR = re.compile(rf"(?<![\d./])({_DOSE_NUMBER}(?:\s*/\s*{_DOSE_NUMBER})+)$")
_DOSE = re.compile(rf"(?<![\d./])(?P<value>{_DOSE_NUMBER}(?:\s*/\s*{_DOSE_NUMBER})*)\s*"
                   r"(?P<unit>마이크로그램|밀리그램|밀리그람|그램|그람|mcg|μg|µg|ug|mg|g|단위|iu|%)(?![a-z가-힣])")
_DOSE_UNIT = {"마이크로그램": ("mg", .001), "mcg": ("mg", .001), "μg": ("mg", .001), "ug": ("mg", .001),
              "밀리그램": ("mg", 1), "밀리그람": ("mg", 1), "그램": ("mg", 1000), "그람": ("mg", 1000),
              "g": ("mg", 1000), "단위": ("iu", 1)}

def collapse_search_whitespace(text: str) -> str:
    return _SEARCH_WHITESPACE.sub(" ", text).strip(" ")


def normalize_search_text(text: str) -> str:
    return collapse_search_whitespace(text.lower())


def compact_name(text: str) -> str:
    return _SEARCH_WHITESPACE.sub("", unicodedata.normalize("NFKC", text)).lower()


def korean_phrase(text: str) -> bool:
    return bool(re.fullmatch(r"[가-힣 ]+", text))


def phrase_in(field: str, phrase: str) -> bool:
    return (phrase in normalize_search_text(field)
            or (korean_phrase(phrase) and compact_name(phrase) in compact_name(field)))


def product_base(text: str) -> str:
    return _PRODUCT_FORM_END.sub("", text)


def product_dose(match):
    unit, factor = _DOSE_UNIT.get(match["unit"], (match["unit"], 1))
    return unit, tuple(round(float(value) * factor, 9) for value in match["value"].split("/"))


def product_query(text: str):
    text = unicodedata.normalize("NFKC", text).lower().strip()
    match = next((match for match in _DOSE.finditer(text) if match.end() == len(text)), None)
    if match and re.search(r"[a-z가-힣]", text[:match.start()]):
        return compact_name(text[:match.start()]), product_dose(match)
    if (vector := _DOSE_VECTOR.search(text)) and re.search(r"[a-z가-힣]", text[:vector.start()]):
        return compact_name(text[:vector.start()]), ("", tuple(float(value) for value in vector[1].split("/")))
    return compact_name(text), None


def product_dose_matches(name, wanted):
    if wanted is None:
        return False
    label, _, package = unicodedata.normalize("NFKC", name).lower().partition("_(")
    match = _DOSE.search(label.split("(", 1)[0]) or _DOSE.search(package)
    if not match:
        return False
    if not wanted[0]:
        return tuple(float(value) for value in match["value"].split("/")) == wanted[1]
    return product_dose(match) == wanted


def product_query_key(text: str, names: dict) -> str:
    key, _ = product_query(text)
    base = product_base(key)
    if key in names and base in names and names[base] == names[key]:
        return base
    return key


def query_shape(phrase: str, names=(), product_codes=(), citations=()) -> str:
    code = code_key(phrase)
    if code and (code in product_codes or code in citations):
        return "code"
    return "product" if product_query(phrase)[0] in names else "general"


def criteria_phrase(phrase: str, aliases: dict, lookup: dict | None) -> str:
    key, _ = product_query(phrase)
    if canonical := aliases.get(key):
        return canonical
    if lookup and korean_phrase(phrase) and (key in lookup["terms"] or key in lookup["title_terms"]):
        return key
    return phrase


def brand_query(index, phrase):
    if not index:
        return None
    key = product_query_key(phrase, index["aliases"])
    codes = set(index["names"].get(key, ()))
    rows = [row for row in index["rows"] if row[0] in codes]
    if not rows:
        return None
    current = [row for row in rows if row[4] != "삭제"] or rows
    classes = {row[11] for row in current if len(row) > 11 and row[11]}
    return product_base(key), classes


def title_names_brand(title, brand):
    return any(product_base(product_query(name)[0]) == brand
               for clause in PUMMYEONG.findall(title)
               for name in re.split(r"[,，;]|\s+(?:및|등)\b", clause)
               if name.strip())


def criterion_matches_brand(record, brand):
    name, classes = brand
    class_no = "421" if record.get("series") == "hira_onc" else record.get("class_no")
    return class_no in classes or title_names_brand(record["title"], name)


def products_first(shape: str, exact_criterion: bool) -> bool:
    return shape == "product" or (shape == "code" and not exact_criterion)


def search_phrase(terms: list[str]) -> str:
    phrase = normalize_search_text(" ".join(terms))
    return phrase if any(unicodedata.category(char)[0] in "LN" for char in phrase) else ""
