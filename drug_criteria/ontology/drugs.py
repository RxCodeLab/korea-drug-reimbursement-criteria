from collections import defaultdict
import csv
import re

from drug_criteria.contracts.product_names import ingredient_parts
from drug_criteria.ontology.clinical import folded
from drug_criteria.ontology.schema import Node, Source
from drug_criteria.storage.mfds_public import iter_mfds_records


INGREDIENT_CODE = re.compile(r"^\s*\[(M\d+)\]")
INSURANCE_CODE = re.compile(r"[A-Z0-9]\d{8}")
HIRA_CODE = re.compile(r"[0-9]{4}[A-Z0-9]{2}[A-Z]{3}")
ATC_CODE = re.compile(r"[A-Z]\d{2}[A-Z]{2}\d{2}")
DOSE = re.compile(r"\s*(?:\(\s*)?\d+(?:\.\d+)?\s*(?:mg|g|mL|mcg|μg|IU|%|ug|unit)", re.I)
BRAND_FORM = re.compile(r"(?<=[가-힣])(?:프리필드시린지주|필름코팅정|주사액|캡슐|정|주|시럽|점안액|연고|크림|겔)(?:\d.*)?$")
NAMED_FORM = re.compile(r"경구제|주사제|흡입제|점안제|외용제|좌제|비강분무제")


def names(record):
    korean = ingredient_parts(record.get("main_item_ingr", ""))
    english = [name.strip() for name in re.split(r"[|;]", record.get("main_item_ingr_eng", "")) if name.strip()]
    if len(korean) == len(english) and korean:
        return list(zip(korean, english))
    if korean:
        return [(name, "") for name in korean]
    return [("", name) for name in english]


def mfds_ingredients(record, dictionary, source):
    result = set()
    codes = {}
    for part in record.get("main_item_ingr", "").split("|"):
        if match := INGREDIENT_CODE.match(part):
            codes.setdefault(part[match.end():].strip(), set()).add(match[1])
    for korean, english in names(record):
        label = english or korean
        key = folded(label)
        if not key:
            continue
        system = "INN" if english else "NAMED"
        node = Node("ingredient", system, key)
        result.add((node, tuple(sorted(codes.get(korean, ())))))
        for alias in filter(None, (korean, english)):
            dictionary.add(alias, node, source)
    return result


def add_mfds(graph, path, dictionary):
    insurance = defaultdict(list)
    if path is None:
        return insurance
    for filename, record in iter_mfds_records(path):
        source = Source(f"mfds/items/{filename}", record["item_seq"], url=record.get("source_url", ""))
        ingredients = mfds_ingredients(record, dictionary, source)
        product = Node("product", "MFDS_ITEM_SEQ", record["item_seq"], record["item_name"],
                       {"permit_date": record.get("permit_date", ""), "status": record.get("status", ""),
                        "cancel_date": record.get("cancel_date", "")})
        codes = sorted(set(re.split(r"[,|;/\s]+", record.get("edi_code", ""))))
        atcs = {code for code in re.split(r"[,|;/\s]+", record.get("atc_code", "")) if ATC_CODE.fullmatch(code)}
        for node, ingredient_codes in sorted(ingredients, key=lambda row: row[0].id):
            graph.link(node, "has_product", product, source)
            for code in ingredient_codes:
                graph.link(node, "has_ingredient_code", Node("ingredient", "MFDS_MAIN_ITEM_INGR", code), source)
            if len(ingredients) == 1:
                for code in sorted(atcs):
                    graph.link(node, "classified_as", Node("atc", "ATC", code), source)
                brand = DOSE.split(record["item_name"].split("(", 1)[0])[0].strip()
                dictionary.add(BRAND_FORM.sub("", brand), node, source)
        for code in codes:
            if INSURANCE_CODE.fullmatch(code):
                graph.link(product, "has_insurance_code", Node("product", "HIRA_PRODUCT", code), source)
                insurance[code].append(frozenset(node for node, _ in ingredients))
    return insurance


def add_hira(graph, path, dictionary, insurance):
    unmatched = []
    if path is None:
        return unmatched
    with path.open(encoding="utf-8-sig", newline="") as stream:
        for row in csv.DictReader(stream):
            ingredient_code = row["ingredient_code"].strip().upper()
            product_code = row["product_code"].strip().upper()
            source = Source(row["file"], row["locator"], url=row["url"], release=row["release"],
                            sha256=row.get("sha256", ""))
            if not HIRA_CODE.fullmatch(ingredient_code) or not INSURANCE_CODE.fullmatch(product_code):
                unmatched.append({"kind": "invalid_hira_code", "ingredient_code": ingredient_code,
                                  "product_code": product_code, "file": source.file, "locator": source.locator,
                                  "release": source.release})
                continue
            official = Node("ingredient", "HIRA_INGREDIENT", ingredient_code)
            product = Node("product", "HIRA_PRODUCT", product_code)
            graph.link(official, "has_product", product, source)
            candidates = insurance.get(product_code)
            if candidates and all(len(choice) == 1 for choice in candidates):
                unique = set.union(*(set(choice) for choice in candidates))
                if len(unique) == 1:
                    graph.link(next(iter(unique)), "has_ingredient_code", official, source)
                    continue
            name = DOSE.split(row["ingredient_name"])[0].strip()
            matches = {node for start, end, node, _ in dictionary.matches(name, {"ingredient"})
                       if start == 0 and end == len(name)}
            if len(matches) == 1 and name:
                graph.link(next(iter(matches)), "has_ingredient_code", official, source, "dictionary", 90)
            elif name and not candidates:
                node = Node("ingredient", "INN" if name.isascii() else "NAMED", folded(name))
                dictionary.add(name, node, source)
                graph.link(node, "has_ingredient_code", official, source, "dictionary", 82)

    return unmatched


def title_ingredients(graph, revision, title, evidence, dictionary):
    matches = set()
    for start, end, node, source in dictionary.matches(title, {"ingredient"}):
        graph.link(revision, "has_ingredient", node, evidence(start, end), "dictionary", 89, source)
        matches.add(node.id)
    return matches
