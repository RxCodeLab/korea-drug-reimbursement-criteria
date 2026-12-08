import re
from collections import defaultdict
from decimal import Decimal
from fractions import Fraction
from unicodedata import normalize

from drug_criteria.contracts.criteria_constants import CLASS_HEADER, PUMMYEONG
from drug_criteria.contracts.hira_products import drug_class_no
from drug_criteria.contracts.product_names import ingredient_parts
from drug_criteria.search.query_shape import compact_name, normalize_search_text


_PERMIT_QUALIFIER = re.compile(r"\s*\(\s*(?:host|숙주)\s*:.*\)\s*$", re.IGNORECASE)
_PARENTHESIS = re.compile(r"\(([^()]*)\)")
_FORM = re.compile(r"\s*(?:(?:복합|일반형|서방형)\s*)?(?:경구제|주사제|외용제|흡입제|점안제|비강분무제|좌제|연고제|액제|패취제|서방형제제|시럽제|제제|복합제)$")
_COMBINATION = re.compile(r"\s*(?:\+|·|\s및\s)\s*")
_ENGLISH_PARTS = re.compile(r"\s*(?:[|/·ㆍ]|\s+\+\s+)\s*")
_RATIO = re.compile(r"\s*\(\s*\d+\s*:\s*\d+\s*\)$")
_ACTIVE_FORMS = {
    "apixaban micronized": "apixaban",
    "atorvastatin calcium": "atorvastatin",
    "atorvastatin calcium hydrate": "atorvastatin",
    "atorvastatin calcium trihydrate": "atorvastatin",
    "budesonide micronized": "budesonide",
    "clavulanate potassium": "clavulanate",
    "clopidogrel bisulfate": "clopidogrel",
    "clopidogrel hydrogen sulfate": "clopidogrel",
    "formoterol fumarate hydrate": "formoterol fumarate",
    "pitavastatin calcium": "pitavastatin",
    "rosuvastatin calcium": "rosuvastatin",
    "rosuvastatin calcium micronized": "rosuvastatin",
    "valsartan sodium hydrate": "valsartan",
}
_COMPANY_FORM = re.compile(r"\((?:유|주)\)|주식회사|유한회사")
_ION_KEPT = r"(?<!ferrous)(?<!ferric)(?<!cupric)(?<!stannous)"
_BASE_SUFFIX = re.compile(_ION_KEPT + r"\s+(?:sodium|potassium|calcium|phosphate|(?:bi|hydrogen )?sulfate|"
                          r"hydrochloride|hydrobromide|(?:mono|di|tri|hemi)?hydrate|micronized)$")
_SEARCH_SALT = re.compile(_ION_KEPT + r"\s+(?:maleate|tartrate|citrate|acetate|succinate|besylate|fumarate)$")
_BIOLOGIC_QUALIFIER = re.compile(r"\s*\((?:rdna|recombinant|유전자재조합)\)$")
_KOREAN_SALT = re.compile(r"(?:황산수소염|황산염|황산수소|염산염|염산|인산염|나트륨|칼슘|칼륨|수화물|미분화)$")
_CLASS_PREFIX = re.compile(r"^(?:[a-z가-힣]+\s+){1,5}(?:조절제|길항제|억제제)\s+")
_PEN_DEVICE = r"솔로스타|플렉스펜|퀵펜|플렉스터치"
_NUMBER = r"(?:[0-9]{1,3}(?:,[0-9]{3})+|[0-9]+)(?:\.[0-9]+)?"
_AMOUNT = r"밀리그램|밀리그람|마이크로그램|그램|그람|mcg|μg|µg|ug|mg|kg|g|iu|단위|%"
_VOLUME = r"밀리리터|ml"
_SALE_UNIT = r"정|캡슐|캅셀|캡셀|회|병|관|펜|앰플|포|vial|tab"
_DOSE = re.compile(rf"(?<![\d./])(?P<values>{_NUMBER}(?:\s*,\s*{_NUMBER})*)\s*"
                   rf"(?P<unit>{_AMOUNT})(?![a-z])"
                   rf"(?:\s*/\s*(?:(?P<volume>{_NUMBER})?\s*(?P<ml>{_VOLUME})(?![a-z])|1\s*(?:{_SALE_UNIT})))?")
_VECTOR = re.compile(rf"(?<![\d./])(?P<values>{_NUMBER}(?:\s*/\s*{_NUMBER})+)\s*(?P<unit>{_AMOUNT})(?![a-z])")
_DOSE_FRAGMENT = re.compile(rf"{_NUMBER}\s*(?:[/]|(?:u|usp|i\.u\.|meq|mmol)(?![a-z]))")
_TITLE_ROUTES = {
    "경구제": {"oral"}, "주사제": {"injection"}, "흡입제": {"inhalation"},
    "점안제": {"eye"}, "인공누액제": {"eye"}, "비강분무제": {"nasal"}, "좌제": {"suppository"},
    "연고제": {"skin"}, "패취제": {"skin"}, "외용제": {"skin", "eye", "nasal"},
}
_LABEL_ROUTES = (
    (r"점안|안연고", "eye"), (r"흡입|터부헬러|터뷰헬러", "inhalation"), (r"비강|나잘", "nasal"),
    (rf"주사|일회용\s*펜|{_PEN_DEVICE}|(?:주|앰플|바이알|프리필드(?:시린지|펜))(?=\s*(?:[0-9]|$))", "injection"),
    (r"좌약|좌제|질정|질연질캡슐", "suppository"),
    (r"(?:크림|연고|패취|패치|겔|로션)(?=\s*(?:[0-9]|$))", "skin"),
    (r"(?:정|캡슐|캅셀|캡셀|시럽|현탁액|과립)(?=\s*(?:[0-9]|$))", "oral"),
)
_UNITS = {
    "g": ("mg", 1000), "그램": ("mg", 1000), "그람": ("mg", 1000), "kg": ("mg", 1_000_000),
    "mcg": ("mg", "0.001"), "μg": ("mg", "0.001"), "µg": ("mg", "0.001"),
    "ug": ("mg", "0.001"), "마이크로그램": ("mg", "0.001"), "밀리그램": ("mg", 1),
    "밀리그람": ("mg", 1), "단위": ("iu", 1),
}


def evidence_text(text):
    return normalize_search_text(normalize("NFKC", text))


def normalized_ingredient(name):
    return evidence_text(_PERMIT_QUALIFIER.sub("", name))


def active_form(name):
    return _ACTIVE_FORMS.get(name, base_ingredient(name, strip_search_salts=False))


def base_ingredient(name, *, strip_search_salts=True):
    name = _BIOLOGIC_QUALIFIER.sub("", normalized_ingredient(name))
    base = _BASE_SUFFIX.sub("", name)
    if strip_search_salts:
        base = _SEARCH_SALT.sub("", base)
    while base != name:
        name = base
        base = _BASE_SUFFIX.sub("", name)
        if strip_search_salts:
            base = _SEARCH_SALT.sub("", base)
    return name


def korean_ingredient_base(name):
    name = _BIOLOGIC_QUALIFIER.sub("", normalized_ingredient(name))
    while (base := _KOREAN_SALT.sub("", name).strip()) and base != name:
        name = base
    return name


def product_label(name):
    return name.split("_", 1)[0].split("(", 1)[0].strip()


def manufacturer_key(name):
    return _COMPANY_FORM.sub("", compact_name(name))


def permit_classes(products, permits):
    missing = [row for row in products if not drug_class_no(row.get("class_no"))]
    if not missing:
        return {}
    by_edi, by_label = defaultdict(set), defaultdict(set)
    for permit in permits:
        if not (number := drug_class_no(permit.get("class_no"))):
            continue
        for code in re.split(r"[\s,;|/]+", permit.get("edi_code", "").upper()):
            if code:
                by_edi[code].add(number)
        label = permit["item_name"]
        maker = manufacturer_key(permit.get("entp_name", ""))
        if maker:
            by_label[compact_name(label), maker].add(number)
    classes = {}
    for row in missing:
        code = row["insurance_code"]
        label = row["name"].split("_(", 1)[0]
        observed = by_edi.get(code.upper()) or by_label.get((compact_name(label), manufacturer_key(row["manufacturer"])))
        if observed:
            classes[code] = next(iter(observed)) if len(observed) == 1 else ""
    return classes


def known_compositions(products, permits):
    by_label, by_full_label, aliases = defaultdict(set), defaultdict(set), defaultdict(set)
    for item in permits:
        ko = ingredient_parts(item.get("main_item_ingr", ""))
        en = ingredient_parts(item.get("main_item_ingr_eng", ""))
        if len(ko) > 1:
            en = [word for name in en for word in _ENGLISH_PARTS.split(name) if word]
        members = frozenset(normalized_ingredient(name) for name in en)
        if not ko or len(ko) != len(members) or not all(re.search("[a-z]", member) for member in members):
            continue
        name = item["item_name"]
        by_label[compact_name(product_label(name))].add(members)
        by_full_label[compact_name(name)].add(members)
        for member in members:
            aliases[compact_name(member)].add(member)
        if len(members) == 1:
            member, = members
            for alias in (*ko, *en, normalized_ingredient(ko[0])):
                aliases[compact_name(alias)].add(member)

    names = {alias: next(iter(members)) for alias, members in aliases.items() if len(members) == 1}
    by_code, observed = defaultdict(set), defaultdict(set)
    for row in products:
        if not row["ingredient_code"]:
            continue
        label = row["name"].split("_(", 1)[0]
        matches = by_full_label.get(compact_name(label)) or by_label.get(compact_name(product_label(label)), ())
        by_code[row["ingredient_code"]].update(matches)
        listed = [part for part in _PARENTHESIS.findall(label)
                  if compact_name(part) not in {"유전자재조합", "수출용"}]
        if len(listed) == 1 and (ordered := labelled_ingredients(listed[0], names)):
            observed[row["ingredient_code"]].add(frozenset(ordered))
    return names, {code: next(iter(members)) for code, members in by_code.items()
                   if len(members) == 1 and observed[code] <= members}


def named_compositions(products, permits, names):
    aliases, full_labels, labels = defaultdict(set), defaultdict(set), defaultdict(set)
    for key, member in names.items():
        aliases[key].add(active_form(member))
    for item in permits:
        korean = set(ingredient_parts(item.get("main_item_ingr", "")))
        english = ingredient_parts(item.get("main_item_ingr_eng", ""))
        components = {normalized_ingredient(part) for value in english
                      for part in _ENGLISH_PARTS.split(_RATIO.sub("", value)) if part}
        korean_count = sum(len(re.split(r"[·ㆍ]", value)) for value in korean)
        if not korean_count or korean_count != len(components) or not all(re.search("[a-z]", v) for v in components):
            continue
        members = frozenset(active_form(member) for member in components)
        label = item["item_name"]
        full_labels[compact_name(label)].add(members)
        labels[compact_name(product_label(label))].add((manufacturer_key(item.get("entp_name", "")), members))
        for name in components | members:
            aliases[compact_name(name)].add(active_form(name))
        if len(members) == 1:
            for name in korean:
                aliases[compact_name(name)].update(members)
    for variant, active in _ACTIVE_FORMS.items():
        if aliases.get(compact_name(active)) == {active}:
            aliases[compact_name(variant)].add(active)
    resolved = {}
    for row in products:
        label = row["name"].split("_(", 1)[0]
        company = manufacturer_key(row["manufacturer"])
        matches = full_labels.get(compact_name(label)) or {
            members for maker, members in labels.get(compact_name(product_label(label)), ())
            if not maker or not company or maker == company
        }
        if len(matches) == 1:
            resolved[row["insurance_code"]] = next(iter(matches))
    return {key: next(iter(members)) for key, members in aliases.items() if len(members) == 1}, resolved


def labelled_ingredients(text, names):
    if member := names.get(compact_name(text)):
        return [member]
    parts = re.split(r"[,;+·]", text)
    members = [names.get(compact_name(part)) for part in parts]
    return members if all(members) and len(set(members)) == len(parts) else []


def amount(number, unit, volume=None):
    family, factor = _UNITS.get(unit, (unit, 1))
    value = Fraction(Decimal(number.replace(",", ""))) * Fraction(str(factor))
    if volume is not None:
        denominator = Fraction(Decimal((volume or "1").replace(",", "")))
        if denominator <= 0:
            return None
        return f"{family}/ml", value / denominator
    return family, value


def strengths(text):
    found = set()
    for match in _DOSE.finditer(text):
        following = text[match.end():].lstrip()
        if following.startswith("/") and not re.match(rf"/\s*(?:{_SALE_UNIT})(?![a-z])", following):
            return {None}
        numbers = [number[0] for number in re.finditer(_NUMBER, match["values"])]
        volume = (match["volume"] or "1") if match["ml"] else None
        found.update(amount(number, match["unit"], volume) for number in numbers)
    return found


def ingredient_expression(text, names):
    expression = _FORM.sub("", text.strip(" ,，;")).strip()
    combination = "복합" in text
    parts = _COMBINATION.split(expression)
    if combination:
        parts = [part for group in parts for part in re.split(r",\s*(?=[A-Za-z가-힣])", group)]
    result = {}
    for part in parts:
        values = strengths(part)
        label = re.sub(r"\(micronized\)\s*", "", _DOSE.sub("", part)).strip()
        label = _CLASS_PREFIX.sub("", label)
        member = names.get(compact_name(label))
        if not member or member in result or None in values:
            return {}
        result[member] = values
    if combination and len(result) < 2:
        return {}
    return result


def criterion_profiles(title, names, *, brand_only=False, body_profiles=False):
    title = evidence_text(CLASS_HEADER.sub("", title))
    has_stated_strength = bool(strengths(title) or _DOSE_FRAGMENT.search(title))
    scopes, start = [], 0
    for match in PUMMYEONG.finditer(title):
        scopes.append((title[start:match.start()].strip(" ,，;"), match[1]))
        start = match.end()
    if tail := title[start:].strip(" ,，;"):
        scopes.append((tail, ""))
    if any(head.startswith(("+", "·", "및 ")) for head, _ in scopes):
        return

    for head, brands in scopes:
        expression = re.sub(r"프리필드\s*시린지\s*(?=주사제$)", "", head) if brand_only else head
        parts = ingredient_expression(expression, names)
        if not parts or (brand_only and not brands):
            continue
        if _DOSE_FRAGMENT.search(_DOSE.sub("", head)) or "/" in _DOSE.sub("", head):
            continue
        brand_strengths = strengths(brands)
        incomplete = _DOSE.sub("", brands)
        if None in brand_strengths or _DOSE_FRAGMENT.search(incomplete) or re.search(r"[/]\s*\d", incomplete):
            continue
        if brand_strengths and not body_profiles:
            if len(parts) != 1:
                continue
            member, = parts
            overlap = parts[member] & brand_strengths if parts[member] else brand_strengths
            if not overlap:
                continue
            parts[member] = overlap
        if body_profiles or not has_stated_strength or any(parts.values()):
            yield parts, head, brands


def criterion_brand_matches(brand_clause, product):
    actual = compact_name(product_label(product))
    for brand in re.split(r"[,，;]|\s+(?:및|등)\b", brand_clause):
        named = compact_name(brand)
        if named and (actual == named or (actual.startswith(named) and actual[len(named):len(named) + 1].isdigit())):
            return True
    return False


def criterion_routes(text):
    return {route for label, routes in _TITLE_ROUTES.items() if label in text for route in routes}


def matches_route(name, allowed):
    if not allowed:
        return True
    return product_route_and_form(name)[0] in allowed


def product_route_and_form(name):
    label = evidence_text(re.sub(r"\([^()]*\)", "", name.split("_(", 1)[0]))
    route = next((route for pattern, route in _LABEL_ROUTES if re.search(pattern, label)), "")
    forms = {
        "oral": r"(?:구강붕해|서방|장용|설하|츄어블)(?=(?:형|코팅)?(?:정|캡슐)\s*(?:\d|$))"
                r"|(?:캡슐|캅셀|캡셀|시럽|현탁액|과립|정)(?=\s*(?:\d|$))",
        "injection": rf"(?:프리필드|일회용\s*)펜|{_PEN_DEVICE}|프리필드(?:시린지|주)|바이알|앰플",
        "inhalation": r"터부헬러|터뷰헬러|엘립타|디스커스|에어로스피어|네뷸|흡입액|흡입가루|흡입분말",
        "skin": r"크림|연고|패[취치]|겔|로션",
    }
    match = re.search(forms.get(route, r"(?!)"), label)
    form = match[0] if match else route
    if route == "injection" and re.fullmatch(_PEN_DEVICE, form):
        form = "프리필드펜"
    return route, {"캅셀": "캡슐", "캡셀": "캡슐", "터뷰헬러": "터부헬러",
                   "패치": "패취", "흡입가루": "흡입분말", "일회용 펜": "프리필드펜",
                   "일회용펜": "프리필드펜"}.get(form, form)


def product_strengths(name, members, names):
    text = evidence_text(name)
    label, _, package = text.partition("_(")
    if len(members) == 1:
        if _VECTOR.search(label):
            return {}
        values = strengths(label) or strengths(package)
        return {next(iter(members)): next(iter(values))} if len(values) == 1 and None not in values else {}
    for part in _PARENTHESIS.findall(label):
        amounts = ingredient_expression(part, names)
        if amounts.keys() == members and all(len(values) == 1 for values in amounts.values()):
            return {member: next(iter(values)) for member, values in amounts.items()}
    vector = _VECTOR.search(label)
    if vector:
        numbers = vector["values"].split("/")
        for part in _PARENTHESIS.findall(label):
            order = labelled_ingredients(part, names)
            if len(order) == len(numbers) and set(order) == members:
                return {member: amount(number.strip(), vector["unit"]) for member, number in zip(order, numbers)}
    return {}


def matches_strengths(required, offered):
    return all(not values or offered.get(member) in values for member, values in required.items())
