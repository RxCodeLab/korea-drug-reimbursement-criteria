import json
import re
from collections import defaultdict
from hashlib import sha256
from itertools import permutations

from drug_criteria.contracts.criterion_codes import code_key
from drug_criteria.contracts.ingredient_keys import composition_key, ingredient_key, korean_core
from drug_criteria.contracts.moiety_synonyms import MOIETY_CLASSES
from drug_criteria.contracts.product_names import title_brands
from drug_criteria.search.product_membership import LABEL_SPLIT, ProductMembership, permit_mismatches, plain
from drug_criteria.search.query_shape import compact_name


TARGET_TYPES = {"ingredient": "성분", "ingredient_combination": "복합 성분"}
CODE_SCHEMES = {"product": ("약가기준 보험코드", "제품"), "ingredient": ("주성분코드", "성분")}
CRITERION_KINDS = {"succeeds", "references", "applies_mutatis_mutandis"}
CANDIDATE = "candidate"
TARGET_ROOT = "targets"
TARGET_PAGES = "targets/drug"
TARGET_INDEX = "targets/index.json"
TARGET_CODES = "targets/codes"
INDEX_VERSION = 1
TARGET_LINK = "이 대상의 급여·가격·관련 근거 보기 →"
INDEX_GZIP_LIMIT = 100_000
SHARD_GZIP_LIMIT = 20_000
PAGE_GZIP_LIMIT = 150_000
COMBINATION_SEPARATORS = ("", "/", "+", ",", "·")
ORDERED_PARTS = 4
SLUG = re.compile(r"[^a-z0-9]+")
CODE_SHARD = re.compile(r"[a-z0-9]{9}")


def node_parts(node):
    return node.get("parts") or [node["id"]]


def target_nodes(relations, title_targets, hira_items):
    nodes = {}
    for record in relations:
        if record["kind"] == CANDIDATE:
            continue
        for node in (record["subject"], record["target"]):
            if node["type"] in TARGET_TYPES:
                nodes.setdefault(node["id"], node)
    for item in sorted(hira_items):
        for node in title_targets.get(item, ()):
            if node["type"] in TARGET_TYPES:
                nodes.setdefault(node["id"], node)
    return nodes


def node_moieties(node, moiety, known):
    parts = sorted(moiety.identity(composition_key(node_parts(node), strip_salts=False)) or ())
    if len(parts) == 1 and parts[0] not in known and (pieces := moiety.split(parts[0], known)):
        parts = sorted(set(pieces))
    return parts


def canonical_nodes(nodes, moiety, known=frozenset(), override=None):
    canonical, merged = {}, defaultdict(list)
    for identifier, node in sorted(nodes.items()):
        parts = sorted((override or {}).get(identifier) or node_moieties(node, moiety, known))
        key = " + ".join(parts)
        canonical[identifier] = key
        merged[key].append((node, parts))
    targets = {}
    for key, group in merged.items():
        own = next((node for node, _ in group if node["id"] == key), None)
        if own and own.get("label"):
            label = own["label"]
        elif len(group) == 1:
            label = group[0][0].get("label") or key
        else:
            label = key[:1].upper() + key[1:]
        parts = group[0][1]
        targets[key] = {"type": "ingredient_combination" if len(parts) > 1 else "ingredient", "label": label,
                        "parts": parts if len(parts) > 1 else [],
                        "forms": sorted({node.get("label") or node["id"] for node, _ in group if node["id"] != key})}
    return canonical, targets


def code_scheme(code, kind):
    scheme, level = CODE_SCHEMES[kind]
    return [scheme, level]


def brand_rows(names, rows):
    found = []
    for name in names:
        wanted = plain(name)
        head = plain(re.split(r"[\s(0-9]", name.strip(), maxsplit=1)[0])
        hits = [row for text, row in rows if wanted and text.startswith(wanted)]
        if not hits and len(head) >= 3:
            hits = [row for text, row in rows if text.startswith(head)]
        found += hits
    return found


def brand_overrides(nodes, canonical, relations, title_targets, hira_entries, products, membership):
    members = membership.members
    attached = set(members.values())
    titles = defaultdict(set)
    for record in relations:
        target = record["target"]
        if record["kind"] == "applies_to" and target["id"] in nodes:
            titles[target["id"]].add((record["subject"].get("label") or "", target.get("label") or ""))
    for entry in hira_entries:
        for node in title_targets.get(entry["block_identity"], ()):
            if node["id"] in nodes:
                titles[node["id"]].add((entry.get("title") or "", node.get("label") or ""))
    named = [(plain(row["name"].split("_(", 1)[0]), row) for row in products]
    overrides, claims, merges = {}, defaultdict(set), []
    for identifier in sorted(nodes):
        key = canonical[identifier]
        if frozenset(key.split(" + ")) in attached:
            continue
        brands = sorted({brand for title, label in titles[identifier] for brand in title_brands(title, label)})
        rows = brand_rows(brands, named) if brands else []
        found = {members[row["insurance_code"]] for row in rows
                 if row["coverage"] != "삭제" and row["insurance_code"] in members}
        if len(found) == 1 and " + ".join(sorted(next(iter(found)))) != key:
            overrides[identifier] = sorted(next(iter(found)))
            merges.append({"node": identifier, "brands": brands, "moiety": " + ".join(sorted(next(iter(found)))),
                           "rule": "품명 품목의 성분"})
            continue
        codes = sorted({row["ingredient_code"] for row in rows if row["ingredient_code"]
                        and row["insurance_code"] not in members and membership.listed(row["ingredient_code"], {}) is None})
        if not found and codes:
            for code in codes:
                claims[code].add(frozenset(key.split(" + ")))
            merges.append({"node": identifier, "brands": brands, "moiety": key, "codes": codes,
                           "rule": "품명 품목의 주성분코드"})
    return overrides, {code: next(iter(keys)) for code, keys in claims.items() if len(keys) == 1}, merges


def class_targets(nodes, membership, merged, classes=MOIETY_CLASSES):
    entries = {ingredient_key(entry["name"]): entry for entry in classes}
    found = {}
    present = set(membership.members.values()) | {frozenset(target["parts"] or [key]) for key, target in merged.items()}
    for identifier in sorted(nodes):
        if (entry := entries.get(identifier)) is None:
            continue
        allowed = frozenset(entry["members"])
        if entry["match"] == "exact":
            keys = [frozenset({member}) for member in entry["members"] if frozenset({member}) in present]
        else:
            keys = [key for key in present if key and key <= allowed]
        found[identifier] = sorted(" + ".join(sorted(key)) for key in keys)
    return found


def class_target(key):
    parts = key.split(" + ")
    return {"type": "ingredient_combination" if len(parts) > 1 else "ingredient", "label": key[:1].upper() + key[1:],
            "parts": parts if len(parts) > 1 else [], "forms": []}


def prepare_membership(relations, title_targets, hira_entries, products, permits):
    hira_items = {entry["block_identity"] for entry in hira_entries}
    membership = ProductMembership(products, permits)
    every = target_nodes(relations, title_targets, hira_items)
    class_ids = {ingredient_key(entry["name"]) for entry in MOIETY_CLASSES}
    nodes = {identifier: node for identifier, node in every.items() if identifier not in class_ids}
    canonical, merged = canonical_nodes(nodes, membership.moiety, membership.known)
    overrides, claims, merges = brand_overrides(nodes, canonical, relations, title_targets, hira_entries, products,
                                                membership)
    if overrides:
        canonical, merged = canonical_nodes(nodes, membership.moiety, membership.known, overrides)
    if claims:
        membership.assign(claims)
    classes = class_targets({key: every[key] for key in every.keys() & class_ids}, membership, merged)
    for keys in classes.values():
        for key in keys:
            merged.setdefault(key, class_target(key))
    return {"membership": membership, "canonical": canonical, "merged": merged, "merges": merges, "classes": classes}


def routed(record, canonical, classes):
    target = record["target"]
    if target["type"] not in TARGET_TYPES:
        return [record]
    if target["id"] in classes:
        return [record | {"target": target | {"id": key}} for key in classes[target["id"]]]
    if target["id"] in canonical:
        return [record | {"target": target | {"id": canonical[target["id"]]}}]
    return [record]


def assemble_targets(relations, title_targets, hira_entries, products, permits, prepared=None):
    prepared = prepared or prepare_membership(relations, title_targets, hira_entries, products, permits)
    membership, canonical, merged, merges = (prepared[key] for key in ("membership", "canonical", "merged", "merges"))
    classes = prepared.get("classes", {})
    by_key = {frozenset(target["parts"] or [identifier]): identifier for identifier, target in merged.items()}
    targets = {identifier: {
        "id": identifier, **node, "applies": [], "regimens": [], "related": [], "candidates": [], "hira": [],
        "products": set(), "ingredient_codes": set(), "permits": set(), "korean_names": set(), "combinations": [],
    } for identifier, node in sorted(merged.items())}
    relations = [copy for record in relations for copy in routed(record, canonical, classes)]
    items = defaultdict(set)
    for record in relations:
        target = record["target"]
        if record["kind"] == "applies_to" and target["id"] in targets:
            targets[target["id"]]["applies"].append(record)
            items[target["id"]].add(record["subject"]["item_id"])
        elif record["kind"] == "parent_of" and record["subject"]["type"] == "regimen" and target["id"] in targets:
            targets[target["id"]]["regimens"].append(record)
    revisions = defaultdict(set)
    for identifier, values in items.items():
        for value in values:
            revisions[value].add(identifier)
    for record in relations:
        if record["kind"] not in CRITERION_KINDS:
            continue
        subject = record["subject"]
        item = subject.get("item_id") if subject["type"] == "revision" else subject["id"]
        other = record["target"]["id"] if record["target"]["type"] == "criterion" else None
        for identifier in revisions.get(item, set()) | revisions.get(other, set()):
            targets[identifier]["related"].append(record)
    for record in relations:
        if record["kind"] != CANDIDATE:
            continue
        subject, target = record["subject"], record["target"]
        found = {target["id"]} & targets.keys() if target["type"] in TARGET_TYPES else set()
        item = subject.get("item_id") if subject["type"] == "revision" else subject["id"]
        other = target["id"] if target["type"] == "criterion" else None
        for identifier in found | revisions.get(item, set()) | revisions.get(other, set()):
            targets[identifier]["candidates"].append(record)
    for entry in sorted(hira_entries, key=lambda entry: entry["block_identity"]):
        for node in title_targets.get(entry["block_identity"], ()):
            for identifier in classes.get(node["id"]) or [canonical.get(node["id"])]:
                if identifier in targets:
                    targets[identifier]["hira"].append(entry["block_identity"])
    by_code = {row["insurance_code"]: row for row in products}
    for key, identifier in by_key.items():
        targets[identifier]["permits"] |= membership.permits.get(key, set())
        targets[identifier]["label_names"] = sorted(membership.label_texts.get(key, ()))
        if len(key) == 1:
            targets[identifier]["korean_names"] |= membership.korean.get(next(iter(key)), set())
        else:
            targets[identifier]["part_names"] = [sorted(membership.korean.get(part, set()) | {part}) for part in sorted(key)]
            targets[identifier]["combined_names"] = sorted(membership.combined.get(key, ()))
    for code, members in membership.members.items():
        if (identifier := by_key.get(members)) is not None:
            targets[identifier]["products"].add(code)
    for identifier, target in targets.items():
        for part in target["parts"]:
            if part in targets:
                targets[part]["combinations"].append(identifier)
    for target in targets.values():
        target["ingredient_codes"] = {by_code[code]["ingredient_code"] for code in target["products"]
                                      if by_code[code]["ingredient_code"]}
        target["items"] = sorted({record["subject"]["item_id"] for record in target["applies"]})
    for merge in merges:
        targets[canonical[merge["node"]]].setdefault("brand_merges", []).append(merge)
    for identifier, keys in classes.items():
        for key in keys:
            targets[key].setdefault("classes", []).append(identifier)
    return targets


def code_entries(targets, products):
    by_code = {row["insurance_code"]: row for row in products}
    entries = defaultdict(list)
    for identifier, target in sorted(targets.items()):
        for code in sorted(target["products"]):
            row = by_code[code]
            entries[code.lower()].append([*code_scheme(code, "product"), identifier, row["effective_date"]])
        for code in sorted(target["ingredient_codes"]):
            entries[code.lower()].append([*code_scheme(code, "ingredient"), identifier, ""])
    return dict(sorted(entries.items()))


def orders(parts):
    return permutations(parts) if len(parts) <= ORDERED_PARTS else [tuple(parts)]


def combination_names(part_names):
    choices = [sorted({korean_core(name) or name for name in names if re.search("[가-힣]", name)})[:1]
               + [name for name in names if not re.search("[가-힣]", name)][:1] for names in part_names]
    found = set()
    for script in range(2):
        picked = [names[script] if len(names) > script else None for names in choices]
        if None in picked:
            continue
        for order in orders(picked):
            for separator in COMBINATION_SEPARATORS:
                found.add(separator.join(order))
    return found


def target_names(identifier, target):
    names = {identifier, target["label"], *target.get("forms", ()), *target["korean_names"], *target.get("label_names", ())}
    names |= {korean_core(name) for name in target["korean_names"] | set(target.get("label_names", ()))}
    if target["parts"]:
        names |= {separator.join(target["parts"]) for separator in COMBINATION_SEPARATORS}
        names |= combination_names(target.get("part_names", ()))
        for cores in target.get("combined_names", ()):
            names |= {separator.join(order) for order in orders(cores) for separator in COMBINATION_SEPARATORS}
        for text in target.get("label_names", ()):
            parts = [korean_core(part) or part for part in LABEL_SPLIT.split(text) if part]
            if len(parts) > 1:
                names |= {separator.join(order) for order in orders(parts) for separator in COMBINATION_SEPARATORS}
    return names


def name_entries(targets):
    names = defaultdict(set)
    for identifier, target in targets.items():
        for name in target_names(identifier, target):
            if name and (key := compact_name(name)):
                names[key].add(identifier)
    for identifier, target in targets.items():
        for part, part_names in zip(target["parts"], target.get("part_names", ())):
            if part in targets:
                continue
            for name in {part, *part_names, *(korean_core(name) for name in part_names)}:
                if name and (key := compact_name(name)) and key not in names:
                    names[key] = {identifier}
                elif name and key and all(" + " in value for value in names[key]):
                    names[key].add(identifier)
    return {name: sorted(values) for name, values in sorted(names.items())}


def target_slugs(identifiers):
    base = {identifier: SLUG.sub("-", identifier.casefold()).strip("-") or "target" for identifier in identifiers}
    counts = defaultdict(int)
    for slug in base.values():
        counts[slug] += 1
    return {identifier: slug if counts[slug] == 1 else f"{slug}-{sha256(identifier.encode()).hexdigest()[:6]}"
            for identifier, slug in base.items()}


def target_path(slug):
    return f"{TARGET_PAGES}/{slug}.html"


def canonical_bytes(value):
    return (json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n").encode()


def target_files(targets, products, slugs):
    shards = defaultdict(dict)
    for code, entries in code_entries(targets, products).items():
        if code_key(code) == code and (prefix := code_shard(code)):
            shards[prefix][code] = entries
    files = {f"{TARGET_CODES}/{prefix}.json": canonical_bytes(values) for prefix, values in sorted(shards.items())}
    index = {
        "version": INDEX_VERSION,
        "targets": {identifier: [target_path(slugs[identifier]), target["label"], TARGET_TYPES[target["type"]]]
                    for identifier, target in sorted(targets.items())},
        "names": name_entries(targets),
        "shards": {prefix: sha256(files[f"{TARGET_CODES}/{prefix}.json"]).hexdigest() for prefix in sorted(shards)},
    }
    return canonical_bytes(index), files


def code_shard(code):
    return code[:3] if CODE_SHARD.fullmatch(code) else ""


def resolve_targets(index, shards, phrase):
    if not index:
        return []
    code = code_key(phrase)
    matches = []
    if code and (prefix := code_shard(code)):
        for scheme, level, identifier, start in (shards.get(prefix) or {}).get(code, ()):
            matches.append((identifier, f"{scheme} 일치: {code.upper()}"))
    else:
        for identifier in index["names"].get(compact_name(phrase), ()):
            matches.append((identifier, "이름 일치"))
    seen, results = set(), []
    for identifier, reason in matches:
        if identifier in seen or identifier not in index["targets"]:
            continue
        seen.add(identifier)
        path, label, level = index["targets"][identifier]
        results.append({"id": identifier, "path": path, "label": label, "level": level, "reason": reason})
    return results
