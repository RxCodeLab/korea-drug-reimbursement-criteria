import re
from collections import defaultdict

from drug_criteria.contracts.coverage_dates import today_kst
from drug_criteria.contracts.criteria_constants import FORM_SUFFIX
from drug_criteria.contracts.hira_products import PRODUCT_FIELDS, drug_class_no, validate_product
from drug_criteria.contracts.product_names import ingredient_parts
from drug_criteria.contracts.criterion_codes import code_key
from drug_criteria.contracts.ingredient_keys import composition_key
from drug_criteria.search.query_shape import (
    compact_name, normalize_search_text, product_base, product_dose_matches, product_query, product_query_key, query_shape,
)
from drug_criteria.search.names import brand_name, title_head
from drug_criteria.search.product_membership import ProductMembership
from drug_criteria.search.product_identity import (
    active_form, base_ingredient, criterion_brand_matches, criterion_profiles, criterion_routes, ingredient_expression,
    korean_ingredient_base, known_compositions, matches_route, matches_strengths, named_compositions,
    normalized_ingredient, permit_classes,
    product_label, product_route_and_form, product_strengths,
)


_STATUS_NOTE = re.compile(r"^(?:\s*※\s*)?(?:동|본)\s*(?:고시|급여\s*기준|기준)(?:는|은)\s*[^\n]*", re.M)
_WITHDRAWAL = re.compile(r"(?:삭제|철회|폐지)\s*(?:및|되|됩|하였|함|\.|$)|로\s*통합\s*(?:되|됩|하였|함|\.|$)")
_SUCCESSOR = re.compile(r"(?:삭제|폐지|철회)\s*및\s*(.+?)(?:\s*\(고시[^)]*\))?\s*(?:으?로)\s*통합")
_MERGED_INTO = re.compile(r"(.+?)(?:\s*\(고시[^)]*\))?\s*(?:으?로)\s*통합")
_NOTE_DATE = re.compile(r"\(((?:19|20)\d{2})[.\-]\s*(\d{1,2})[.\-]\s*(\d{1,2})\.?\)")
_CLASS_LIMIT = re.compile(r"분류번호\s*\[(\d{3})[^\]]*\].*?한함")
_CLASS_BRAND = re.compile(r"\[(\d{3})[^\]]*\][^\n.]*?\(\s*품명\s*:\s*([^()]+)\)")
_SCOPE_EXCLUSION = re.compile(r"(?:다만[,]?\s*)?([^.;\n]+?)(?:은|는)\s*(?:적용\s*대상에서\s*제외|제외함|별도\s*기준|[“\"]?세부사항)")
_SCOPE_LINE = re.compile(r"^\s*(?:※|다만[, ]).*(?:제외|별도\s*기준)", re.M)
_FORM_MODIFIERS = re.compile(r"프리필드\s*시린지|서방(?:형)?|장용|구강\s*붕해")
_TARGET_LIST = re.compile(r"^[ \t]*※?\s*대상약제\s*[:：]?\s*\n((?:[ \t]*[·ㆍ•]\s*[^\n]+\n?)+)", re.M)
_BODY_WORDS = re.compile(r"[^\n.;]+(?:\.[0-9][^\n.;]*)*")
_DEVICE_SUFFIX = re.compile(r"주(?:[가-힣a-z]*(?:펜|스타|카트리지|바이알))$")
_FORM_REDUCTIONS = (
    (re.compile(r"(?:필름코팅정|장용코팅정|장용정|서방정|서방형정|구강붕해정|츄어블정|저작정|발포정|정제)$"), "정"),
    (re.compile(r"(?:연질캡슐|경질캡슐|서방캡슐|서방성캡슐|장용캡슐|연질캅셀|경질캅셀|서방캅셀|캅셀)$"), "캡슐"),
    (re.compile(r"(?:프리필드시린지주|프리필드주|동결건조주|주사액|주사)$"), "주"),
)
_RUNNING = ("급여", "임의불가")
_SINGLE_USE = re.compile(r"(?:[1일]\s*회용|single[- ]use)", re.I)
_MULTI_DOSE = re.compile(r"(?:다\s*회용|multi[- ]dose)", re.I)
_PREFILLED = re.compile(r"(?:프리필드|prefilled|pre-filled)", re.I)
_PATCH = re.compile(r"(?:패취|패치|transdermal patch)", re.I)
_EXTENDED = re.compile(r"(?:서방|extended[- ]release)", re.I)
_PACKAGE_SCOPE = re.compile(r"^[1일다]\s*회용\s*인공누액제\s*")
# The HIRA 2026-133 popup identifies 2024-235 as the preceding single-use rule.
_REVIEWED_REVISIONS = {"[131]일회용인공누액제sodiumhyaluronate": "[일반원칙]일회용인공누액제"}


def reduced_form(brand):
    for pattern, form in _FORM_REDUCTIONS:
        if (reduced := pattern.sub(form, brand)) != brand and len(reduced) > len(form):
            return reduced
    return brand


def name_variants(name):
    label = product_label(name)
    brand = brand_name(label)
    base = product_base(brand)
    device_base = _DEVICE_SUFFIX.sub("", compact_name(brand))
    reduced = reduced_form(compact_name(brand))
    return {key for name in (name, label, brand, base, device_base, reduced) if len(key := compact_name(name)) >= 2}


def permit_names(permits):
    aliases, labels, ingredients = defaultdict(set), defaultdict(set), defaultdict(set)
    for item in permits:
        english = ingredient_parts(item.get("main_item_ingr_eng", ""))
        korean = ingredient_parts(item.get("main_item_ingr", ""))
        if len(english) != 1 or len(korean) != 1:
            continue
        canonical = normalized_ingredient(english[0])
        if not re.search(r"[a-z]", canonical):
            continue
        name = item["item_name"]
        labels[compact_name(product_label(name))].add(canonical)
        korean_name = normalized_ingredient(korean[0])
        observed_names = {base_ingredient(canonical), canonical, *english, *korean, korean_name,
                          korean_ingredient_base(korean_name)}
        ingredient_keys = {compact_name(value) for value in observed_names if value}
        for key in ingredient_keys:
            ingredients[key].add(canonical)
        for key in name_variants(name) | ingredient_keys:
            aliases[key].add(canonical)
    return aliases, labels, ingredients


def card_name(value, moiety=None):
    members = moiety.identity(sorted(composition_key(value.split(" + "), strip_salts=False))) if moiety else None
    return " + ".join(sorted({base_ingredient(member) for member in members})) if members else base_ingredient(value)


def unique(values):
    return next(iter(values)) if len(values) == 1 else ""


def canonical_product(row, labels, ingredients):
    name = row["name"].split("_(", 1)[0]
    if canonical := unique(labels.get(compact_name(product_label(name)), ())):
        return canonical
    match = re.search(r"\(([^()]+)\)$", name)
    return unique(ingredients.get(compact_name(match[1]), ())) if match else ""


def criterion_body(row):
    return re.split(r"\n\s*-{5,}[^\n]*고시\s*개정\s*전체내용", row.get("body", ""), maxsplit=1)[0]


def withdrawal_note(notes, as_of):
    for note in notes:
        if not _WITHDRAWAL.search(note):
            continue
        date = _NOTE_DATE.search(note)
        if not date or f"{date[1]}{int(date[2]):02}{int(date[3]):02}" <= as_of:
            return note
    return ""


def criterion_links(records, paths, names, brand_names, as_of):
    by_key = defaultdict(list)
    for row in records:
        if row["key"] in paths and not row.get("series") and row["class_no"] and row["effective_date"] <= as_of:
            by_key[row["key"]].append(row)
    current, merged = {}, []
    class_brands = set()
    for key, versions in by_key.items():
        row = max(versions, key=lambda record: (record["effective_date"], record["sequence"]))
        notes = _STATUS_NOTE.findall(criterion_body(row))
        status = withdrawal_note(notes, as_of)
        if row["action"] == "삭제" or status:
            if status:
                after_intro = re.sub(r"^.*?(?:고시|기준)(?:는|은)\s*", "", status)
                after_notice = re.sub(r"^고시\s*제[^()]*\([^)]*\)\s*로\s*", "", after_intro)
                successor = _SUCCESSOR.search(status) or _MERGED_INTO.match(after_notice)
                if successor:
                    merged.append((row, successor[1]))
        else:
            current[key] = row
            class_brands.update(_CLASS_BRAND.findall(" ".join(notes)))
    options, normalized, named, mentioned, successors = (defaultdict(list) for _ in range(5))
    titles = defaultdict(list)
    for key, row in current.items():
        titles[compact_name(title_head(row["title"]))].append(row)
        revised = current.get(_REVIEWED_REVISIONS.get(key))
        if revised and revised["effective_date"] > row["effective_date"]:
            key = revised["key"]
        body = criterion_body(row)
        notes = "\n".join(dict.fromkeys([*_STATUS_NOTE.findall(body), *_SCOPE_LINE.findall(body)]))
        limit = _CLASS_LIMIT.search(notes)
        scope = (limit[1] if limit else "", _SCOPE_EXCLUSION.findall(notes), row["class_no"])
        title_names = {compact_name(FORM_SUFFIX.sub("", title_head(row["title"])))}
        title_names.update(compact_name(name) for line in row.get("approved_aliases", "").splitlines()
                           for name in line.split(","))
        routes = criterion_routes(row["title"])
        shared_form = _PACKAGE_SCOPE.search(row["title"].strip())
        scope_prefix = shared_form[0] if shared_form else ""
        for members, evidence in explicit_compositions(body, brand_names, routes):
            successors[members].append((current[key], evidence, routes, scope, scope_prefix or title_head(row["title"])))
        for required, head, brands in criterion_profiles(row["title"], names):
            exact = len(required) == 1 and any(names.get(name) in required for name in title_names)
            options[frozenset(required)].append((key, required, exact, scope_prefix + head, brands, criterion_routes(head) or routes, scope))
        for required, head, brands in criterion_profiles(row["title"], brand_names, brand_only=True):
            named[frozenset(required)].append((key, required, False, scope_prefix + head, brands, criterion_routes(head) or routes, scope))
        for required, head, brands in criterion_profiles(row["title"], brand_names):
            normalized[frozenset(required)].append((key, required, False, scope_prefix + head, brands, criterion_routes(head) or routes, scope))
        for required, head, brands in criterion_profiles(row["title"], brand_names, body_profiles=True):
            profile_routes = criterion_routes(head) or routes
            if profile_routes:
                mentioned[frozenset(required)].append((key, required, scope_prefix + head, brands, profile_routes, scope, body))
    for old, target in merged:
        successor = unique(titles[compact_name(target)])
        if not successor:
            continue
        allowed = {members for members, _ in explicit_compositions(criterion_body(successor), brand_names,
                                                                     criterion_routes(successor["title"]))}
        for required, head, _ in criterion_profiles(old["title"], brand_names):
            members = frozenset(required)
            if members in allowed:
                named[members].append((successor["key"], required, False, head + " " + title_head(successor["title"]), "",
                                       criterion_routes(successor["title"]), ("", (), successor["class_no"])))
    return options, normalized, named, mentioned, successors, current, class_brands


def explicit_compositions(body, names, routes):
    if not routes or not (listed := _TARGET_LIST.search(body)):
        return
    for line in listed[1].splitlines():
        citation = line.strip(" ·ㆍ•,")
        if required := ingredient_expression(citation, names):
            if not any(required.values()):
                yield frozenset(required), citation


def newer_listed_link(link, row, members, successors, current, class_brands):
    if not link or not members:
        return link
    older = current[link[0]]["effective_date"]
    applicable = [(candidate, evidence) for candidate, evidence, routes, scope, head in successors.get(members, ())
                  if candidate["effective_date"] > older and matches_route(row["name"], routes)
                  and scope_matches(row, scope, class_brands, False) and form_matches(head, row)]
    if applicable:
        newest = max(candidate["effective_date"] for candidate, _ in applicable)
        targets = {candidate["key"]: evidence for candidate, evidence in applicable
                   if candidate["effective_date"] == newest}
        if len(targets) == 1:
            (key, evidence), = targets.items()
            return [key, "literal_criterion_text", sorted(members), evidence]
    return link


def verified_link(row, members, names, options, class_brands, *, require_brand=False):
    if not members or members not in options:
        return None
    offered = product_strengths(row["name"], members, names)
    exact, literal = {}, {}
    product = row["name"]
    for key, required, direct, head, brands, routes, scope in options[members]:
        brand_match = criterion_brand_matches(brands, product)
        if require_brand and brands and not brand_match:
            continue
        if not scope_matches(row, scope, class_brands, brand_match, named_scope=bool(brands)):
            continue
        if not matches_strengths(required, offered) or not matches_route(product, routes) or not form_matches(head, row, brand_match):
            continue
        if direct:
            exact[key] = [key, "ingredient_title_or_alias", sorted(members)]
        else:
            label = normalize_search_text(product_label(row["name"]))
            evidence = label if brand_match else head
            literal[key] = [key, "literal_criterion_text", sorted(members), evidence]
    return unique((exact or literal).values()) or None


def scope_matches(row, scope, class_brands, brand_match, *, named_scope=False):
    limited_class, exclusions, criterion_class = scope
    actual_class = drug_class_no(row.get("class_no")) or drug_class_no(row.get("permit_class"))
    if not actual_class and not brand_match:
        return False
    if named_scope and not brand_match and actual_class != criterion_class:
        return False
    if limited_class:
        known_classes = {number for number, brand in class_brands if criterion_brand_matches(brand, row["name"])}
        if (actual_class and actual_class != limited_class or known_classes and limited_class not in known_classes
                or not actual_class and limited_class not in known_classes and not brand_match):
            return False
    return not any(excludes_product(exclusion, row["name"]) for exclusion in exclusions)


def form_matches(head, row, brand_match=False):
    name = row["name"]
    unit = row.get("unit", "")
    route, form = product_route_and_form(name)
    modified = form == "서방" or bool(_EXTENDED.search(name))
    if (_EXTENDED.search(head) and not modified) or ("일반형" in head and modified):
        return False
    if _PREFILLED.search(head) and not (form.startswith("프리필드") or _PREFILLED.search(name)
            or brand_match and route == "injection" and unit.endswith("/관") and form not in {"바이알", "앰플"}):
        return False
    if _PATCH.search(head) and not _PATCH.search(name):
        return False
    if not (_SINGLE_USE.search(head) or _MULTI_DOSE.search(head)):
        return True
    multi = bool(_MULTI_DOSE.search(name) or route == "eye" and unit.endswith("/병"))
    single = bool(not multi and (_SINGLE_USE.search(name) or route == "eye" and unit.endswith("/관")))
    return bool(_SINGLE_USE.search(head) and single or _MULTI_DOSE.search(head) and multi)


def body_brand(body, name):
    label = product_label(name)
    brand = brand_name(label)
    if len(brand) < 3:
        return ""
    pattern = r"(?<![가-힣a-z0-9])" + r"\s*".join(map(re.escape, compact_name(brand)))
    pattern += r"(?=\s*(?:\d|[,.·/)\n]|(?:은|는|이|가|에|을|를|과|와|의)(?=\s|$)|\s|$)|\s)"
    normalized = normalize_search_text(body)
    if not re.search(pattern, normalized):
        return ""
    _, dose = product_query(label)
    for sentence in _BODY_WORDS.findall(body.lower()):
        if re.search(r"제외|금기|인정하지\s*아니", sentence):
            continue
        for mention in re.finditer(pattern, sentence):
            tail = sentence[mention.end():]
            dose_text = re.match(r"\s*[0-9]+(?:\.[0-9]+)?(?:/[0-9]+(?:\.[0-9]+)?)*\s*(?:마이크로그램|밀리그램|밀리그람|mg|mcg|μg|ug)", tail)
            if not dose_text or dose and product_query(brand + dose_text[0])[1] == dose:
                return normalize_search_text(mention[0] + (dose_text[0] if dose_text else ""))
    return ""


def mentioned_link(row, members, names, options, class_brands):
    hits = {}
    for key, required, head, brands, routes, scope, body in options.get(members, ()):
        if not matches_route(row["name"], routes) or not form_matches(head, row, criterion_brand_matches(brands, row["name"])):
            continue
        if not matches_strengths(required, product_strengths(row["name"], members, names)):
            continue
        evidence = body_brand(body, row["name"])
        if not evidence and len(members) > 1 and "등" in brands and "허가사항 범위" in body:
            label = product_label(row["name"])
            named = re.sub(r"\s*등\s*$", "", brands)
            if product_query(named)[0] == product_query(label)[0]:
                evidence = normalize_search_text(brands)
        if evidence and scope_matches(row, scope, class_brands, criterion_brand_matches(brands, row["name"])):
            hits[key] = [key, "literal_criterion_text", sorted(members), evidence]
    return unique(hits.values()) or None


def excludes_product(exclusion, product):
    if brand := re.search(r"품명\s*:\s*([^()]+)", exclusion):
        return criterion_brand_matches(brand[1], product)
    subject = exclusion.strip(" ※")
    if criterion_brand_matches(subject, product):
        return True
    routes = criterion_routes(subject)
    if not routes or not matches_route(product, routes):
        return False
    modifier = _FORM_MODIFIERS.search(subject)
    return not modifier or compact_name(modifier[0].removesuffix("형")) in compact_name(product_label(product))


def product_index(products, permits, records, catalog, membership=None):
    codes = set()
    for row in products:
        validate_product(row)
        codes.add(row["insurance_code"].upper())
    if len(codes) != len(products):
        raise ValueError("약가기준 게시 품목 수가 수집 자료와 일치하지 않습니다.")
    aliases, labels, ingredients = permit_names(permits)
    code_names = defaultdict(set)
    for row in products:
        if row["ingredient_code"] and (canonical := canonical_product(row, labels, ingredients)):
            code_names[row["ingredient_code"]].add(canonical)
    known_names, compositions = known_compositions(products, permits) if products else ({}, {})
    brand_names, named_members = named_compositions(products, permits, known_names) if products else ({}, {})
    classes = permit_classes(products, permits)
    paths = {row["identity"]: [row["title"], row["path"]] for row in catalog if not row.get("series")}
    options, normalized, named, mentioned, successors, current, class_brands = criterion_links(
        records, paths, known_names, brand_names, today_kst())
    by_edi = {row["insurance_code"]: row for row in products}
    shared = membership or (ProductMembership(products, permits) if products else None)
    membership = shared.members if shared else {}
    held = {row["insurance_code"] for row in shared.review} if shared else set()
    members_by_edi = {}
    for code, row in by_edi.items():
        ingredient = row["ingredient_code"]
        members = named_members.get(code) or frozenset(active_form(member) for member in compositions.get(ingredient, ()))
        if members and ingredient and code not in held:
            members_by_edi[code] = members
    links, catalog_links, rows = {}, {}, []
    product_names, product_cards = defaultdict(set), defaultdict(set)
    running_cards, current_cards = defaultdict(set), defaultdict(set)
    for row in by_edi.values():
        code = row["insurance_code"]
        scoped_row = row | {"permit_class": classes[code]} if code in classes else row
        ingredient = row["ingredient_code"]
        members = named_members.get(code) if code in held else membership.get(code)
        if not members and code not in held and (fallback := members_by_edi.get(code)):
            members = (shared.moiety.identity(sorted(fallback)) if shared else None) or fallback
        if members:
            canonical = " + ".join(sorted({base_ingredient(member) for member in members}))
        else:
            canonical = "" if code in held else base_ingredient(unique(code_names.get(ingredient, ())))
        route, form = product_route_and_form(row["name"])
        group = f"{route}/{form}:" + " + ".join(sorted(members)) if route and members else ingredient or code
        names = name_variants(row["name"])
        for name in names:
            product_names[name].add(code)
            names_for_alias = aliases[name]
            if canonical:
                names_for_alias.add(canonical)
                product_cards[name].add(canonical)
                if row["coverage"] in _RUNNING:
                    running_cards[name].add(canonical)
                if row["coverage"] != "삭제":
                    current_cards[name].add(canonical)
        if canonical:
            aliases[compact_name(canonical)].add(canonical)
        listed = None if code in held else compositions.get(ingredient)
        link = verified_link(scoped_row, listed, known_names, options, class_brands)
        if not link:
            link = verified_link(scoped_row, members_by_edi.get(code), brand_names, named, class_brands, require_brand=True)
        if not link:
            link = verified_link(scoped_row, members_by_edi.get(code), brand_names, normalized, class_brands)
        named_in_text = mentioned_link(scoped_row, members_by_edi.get(code), brand_names, mentioned, class_brands)
        if named_in_text and (not link or (named_in_text[0] == link[0]
                and link[1] == "ingredient_title_or_alias" and named_in_text[2] == link[2])):
            link = named_in_text
        link = newer_listed_link(link, scoped_row, members_by_edi.get(code), successors, current, class_brands)
        if link:
            links[code] = link
            catalog_links[link[0]] = paths[link[0]]
        rows.append([*(row[field] for field in PRODUCT_FIELDS), canonical, group,
                     drug_class_no(scoped_row.get("class_no")) or drug_class_no(scoped_row.get("permit_class"))])
    moiety = shared.moiety if shared else None
    named_cards = {value: card_name(value, moiety) for values in aliases.values() for value in values}
    resolved = {name: unique(product_cards[name]) or unique(running_cards[name]) or unique(current_cards[name])
                if name in product_cards
                else unique({named_cards[value] for value in values}) for name, values in aliases.items()}
    return {"version": 1, "aliases": dict(sorted(resolved.items())),
            "names": {name: sorted(codes) for name, codes in sorted(product_names.items())},
            "rows": rows, "links": links, "criteria": catalog_links}


def product_results(index, phrase):
    if not index:
        return []
    key = product_query_key(phrase, index["aliases"])
    requested, wanted = product_query(phrase)
    shape = query_shape(phrase, index["aliases"], {code.lower() for row in index["rows"] for code in (row[0], row[3])})
    if shape == "general":
        return []
    canonical = index["aliases"].get(key)
    named_codes = set(index["names"].get(key, ()))
    matched = []
    for row in index["rows"]:
        code, ingredient = row[0], row[9]
        if shape == "code" and code_key(phrase) not in (code.lower(), row[3].lower()):
            continue
        if shape == "product" and code not in named_codes and not (canonical and canonical == ingredient):
            continue
        result = dict(zip(PRODUCT_FIELDS, row[:9], strict=True))
        result["ingredient_name"] = ingredient
        result["ingredient_group"] = row[10] if len(row) > 10 else ""
        if code in index["links"]:
            identity = index["links"][code][0]
            result["criterion_title"], result["criterion_path"] = index["criteria"][identity]
        matched.append(result)
    matched.sort(key=lambda row: (
        not (row["insurance_code"] in named_codes and product_dose_matches(row["name"], wanted)
             and product_query(row["name"].split("_(", 1)[0].split("(", 1)[0])[0] == requested),
        row["coverage"] == "삭제", row["insurance_code"] not in named_codes,
        not product_dose_matches(row["name"], wanted),
        not compact_name(row["name"]).startswith(key), row["insurance_code"],
    ))
    return matched


def product_groups(products):
    groups = {}
    for row in products:
        identity = row.get("ingredient_group") or row["ingredient_name"] or row["ingredient_code"] or row["insurance_code"]
        groups.setdefault(identity, []).append(row)
    return list(groups.items())
