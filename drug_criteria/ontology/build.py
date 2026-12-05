from collections import Counter, defaultdict
from dataclasses import replace
import json

from drug_criteria.ontology.clinical import Dictionary, add_curated, condition, extract_clinical, extract_table_conditions
from drug_criteria.ontology.drugs import INSURANCE_CODE, NAMED_FORM, add_hira, add_mfds, title_ingredients
from drug_criteria.ontology.schema import CONDITION_CONCEPTS, CONDITION_FIELDS, Graph, Node, Source, digest
from drug_criteria.ontology.vocabulary import Vocabulary
from drug_criteria.storage.fingerprints import normalized_set_sha256
from drug_criteria.storage.hira_snapshot import digest as snapshot_digest, read_snapshot


CORE_SERIES = {"mohw_drug", "mohw_benefit", "hira_onc", "hira_guideline"}


def placed_files(items):
    return [path for path in sorted(items.glob("*.jsonl")) if "." not in path.stem]


def revisions(items, published=None):
    if not items.is_dir():
        raise ValueError("L1 디렉터리가 없습니다.")
    placed = {}
    for path in placed_files(items):
        with path.open(encoding="utf-8") as stream:
            for line in stream:
                row = json.loads(line)
                if row["series"] != path.stem or any(not row[field] for field in ("item_id", "revision_id")):
                    raise ValueError(f"L1 계열 또는 식별자 오류: {path.name}")
                key = (row["series"], row["revision_id"])
                if key in placed:
                    raise ValueError(f"L1 개정 ID 중복: {key}")
                placed[key] = (row, f"items/{path.name}")
    if not placed:
        raise ValueError("L1 개정 자료가 없습니다.")
    if published:
        rows, manifest = read_snapshot(published, required=True)
        if snapshot_digest(rows) != manifest["records_sha256"]:
            raise ValueError("공개 약제 스냅샷의 원문 해시가 일치하지 않습니다.")
        seen = {(row["item_id"], row["valid_from"], row["source"].get("notice_no"))
                for row, _ in placed.values() if row["series"] == "mohw_drug"}
        for row in rows:
            key = (row["item_id"], row["effective"], row["notice_no"])
            if key in seen:
                continue
            identifier = digest([*key, row["popup_id"], row["popup_sha256"]])[:16]
            record = dict(series="mohw_drug", item_id=row["item_id"], revision_id=identifier,
                          valid_from=row["effective"], valid_to=row["valid_to"], status="in_force",
                          title=row["title"], text=row["text"], action="published_baseline",
                          source={"url": row["popup_url"], "notice_no": row["notice_no"],
                                  "attachment_sha256": row["popup_sha256"], "locator": row["popup_id"]})
            placed["mohw_drug", identifier] = record, "hira_drug_baselines.json"
    return placed


def source_for(row, file):
    source = row["source"]
    return Source(file, source.get("locator", row["revision_id"]) if isinstance(source.get("locator"), str)
                  else row["revision_id"], url=source.get("url") or "", release=source.get("notice_no") or "",
                  sha256=source.get("attachment_sha256") or "")


def revision_node(series, row):
    title = row["title"]
    route = NAMED_FORM.search(title.split("(", 1)[0])
    attributes = {
        "item_id": row["item_id"], "valid_from": row["valid_from"], "valid_to": row["valid_to"],
        "status": row["status"], "action": row.get("action", ""), "route": route[0] if route else "",
        "l1_sha256": digest(row),
    }
    if row["source"].get("kind") == "adjacent_notice" and "unverified_from" in row["source"]:
        attributes["unverified_from"] = row["source"]["unverified_from"]
    if row["source"].get("kind") == "drug_price":
        attributes.update(ceiling_krw=row["ceiling_krw"])
        attributes.update({key: row[key] for key in ("price_status", "grace_until", "grace_ceiling_krw") if key in row})
    return Node("revision", series, row["revision_id"], title, attributes)


def import_fallback(graph, path, placed, nodes, vocabulary):
    if not path:
        return {"accepted": 0, "dictionary_overlap": 0}
    summary = Counter(accepted=0, dictionary_overlap=0)
    spans = defaultdict(list)
    for edge in graph.edges.values():
        if edge["relation"] not in {"mentions", "cites_code", "requires_test", "has_condition"}:
            continue
        target = graph.nodes[edge["target"]]
        kind = target["attributes"].get("type", target["kind"])
        evidence = edge["evidence"]
        spans[edge["subject"], kind, evidence["field"]].append((evidence["start"], evidence["end"]))
    with path.open(encoding="utf-8") as stream:
        for line in stream:
            claim = json.loads(line)
            key = (claim["series"], claim["revision_id"])
            row, file = placed[key]
            revision = nodes[key]
            start, end, quote = claim["start"], claim["end"], claim["quote"]
            field = claim.get("field", "text")
            if (field not in {"text", "title"} or row["status"] == "deleted"
                or type(start) is not int or type(end) is not int or not 0 <= start < end <= len(row[field])
                or row[field][start:end] != quote):
                raise ValueError(f"LLM 후보의 원문 범위가 일치하지 않습니다: {key}")
            kind = claim["kind"]
            attributes = claim.get("attributes", {})
            if (not isinstance(attributes, dict) or "type" in attributes
                    or (kind in CONDITION_FIELDS and attributes.keys() - CONDITION_FIELDS[kind])
                    or (kind not in CONDITION_FIELDS and attributes)):
                raise ValueError(f"LLM 후보의 허용 속성이 아닙니다: {key}")
            if kind in CONDITION_FIELDS:
                Node("condition", "L2", "candidate", attributes={"type": kind, **attributes})
            if any(start < right and left < end for left, right in spans[revision.id, kind, field]):
                summary["dictionary_overlap"] += 1
                continue
            evidence = replace(source_for(row, file), field=field, start=start, end=end)
            concept = None
            if "target" in claim:
                target = claim["target"]
                candidate = Node(target["kind"], target["system"], target["code"])
                registered = graph.nodes.get(candidate.id)
                if registered:
                    concept = Node(candidate.kind, candidate.system, candidate.code,
                                   registered["label"], registered["attributes"])
                elif candidate.id in vocabulary.concepts:
                    concept = candidate
                else:
                    raise ValueError(f"LLM 후보의 사전 개념을 확인할 수 없습니다: {key}")
            if kind in CONDITION_FIELDS:
                if CONDITION_CONCEPTS.get(kind) != (concept.kind if concept else None):
                    raise ValueError(f"LLM 조건 후보에 대상 개념이 없습니다: {key}")
                condition(graph, revision, kind, evidence, "llm", 55, attributes, concept)
            elif concept and concept.kind == kind:
                graph.link(revision, "mentions", concept, evidence, "llm", 55)
            else:
                raise ValueError(f"LLM 후보의 종류가 올바르지 않습니다: {key}")
            summary["accepted"] += 1
    return dict(summary)


def input_fingerprints(items, published, mfds, hira, athena, snomed, fallback):
    groups = {"l1": (items, placed_files(items), "l1")}
    if published is not None:
        files = [published / name for name in ("hira_drug_baselines.json", "hira_drug_baselines.manifest.json")]
        groups["published_hira"] = (published, files, "published_hira")
    if mfds is not None:
        groups["mfds"] = (mfds, list(mfds.glob("*.json")), mfds.name)
    if athena is not None:
        names = ("CONCEPT.csv", "CONCEPT_SYNONYM.csv", "CONCEPT_RELATIONSHIP.csv")
        files = [path for name in names if (path := athena / name).is_file()]
        groups["athena"] = (athena, files, athena.name)
    for key, path in (("hira", hira), ("snomed", snomed), ("llm", fallback)):
        if path is not None:
            groups[key] = (path.parent, [path], path.name)
    return {key: {"name": name, "files": len(files), "sha256": normalized_set_sha256(directory, files)}
            for key, (directory, files, name) in groups.items()}


def build(items, *, published=None, mfds=None, hira=None, athena=None, snomed=None, fallback=None):
    fingerprints = input_fingerprints(items, published, mfds, hira, athena, snomed, fallback)
    placed = revisions(items, published)
    graph = Graph()
    dictionary = Dictionary()
    vocabulary = Vocabulary(athena, snomed)
    vocabulary.index(dictionary)
    vocabulary.add_snomed(dictionary)
    add_curated(dictionary, vocabulary, graph, Source("drug_criteria/ontology/clinical.py", "L2 aliases", release="2"))
    insurance = add_mfds(graph, mfds, dictionary)
    unmatched = add_hira(graph, hira, dictionary, insurance)
    nodes = {key: revision_node(key[0], row) for key, (row, _) in placed.items()}
    coverage = defaultdict(Counter)
    for key, (row, file) in sorted(placed.items()):
        series, revision_id = key
        evidence = source_for(row, file)
        revision = nodes[key]
        criterion = Node("criterion", series, row["item_id"])
        graph.link(criterion, "has_revision", revision, evidence)
        if row.get("supersedes"):
            previous = nodes.get((series, row["supersedes"]))
            if previous:
                graph.link(revision, "supersedes", previous, evidence)
            else:
                unmatched.append({"series": series, "revision_id": revision_id, "kind": "predecessor"})
        coverage[series]["revisions"] += 1
        if row["status"] == "deleted":
            coverage[series]["deleted"] += 1
        if row["source"].get("kind") == "drug_price":
            code = row["product_code"]
            if not INSURANCE_CODE.fullmatch(code):
                raise ValueError(f"약가 개정의 제품코드가 올바르지 않습니다 ({revision_id})")
            start = row["text"].index(f"제품코드 {code}") + len("제품코드 ")
            graph.link(revision, "has_price_product", Node("product", "HIRA_PRODUCT", code),
                       replace(evidence, field="text", start=start, end=start + len(code)))
            continue
        if row["status"] == "deleted":
            continue
        if row["source"].get("kind") != "adjacent_notice" and not title_ingredients(
            graph, revision, row["title"],
            lambda start, end: replace(evidence, field="title", start=start, end=end), dictionary,
        ):
            unmatched.append({"series": series, "item_id": row["item_id"], "revision_id": revision_id,
                              "kind": "ingredient", "title": row["title"]})
        missing_codes = extract_clinical(
            graph, revision, row["text"],
            lambda start, end: replace(evidence, field="text", start=start, end=end),
            vocabulary, dictionary,
        )
        unresolved = [(system, code, replace(evidence, field="text", start=start, end=end))
                      for system, code, start, end in missing_codes]
        unresolved.extend(extract_table_conditions(graph, revision, row.get("tables", ()),
                                                   evidence, vocabulary, dictionary))
        for system, code, span in unresolved:
            unmatched.append({"series": series, "revision_id": revision_id,
                              "kind": f"unresolved_{system.lower()}", "code": code, "field": span.field, "start": span.start, "end": span.end})
            coverage[series][f"unresolved/{system}"] += 1
    llm = import_fallback(graph, fallback, placed, nodes, vocabulary)
    vocabulary.connect(graph)
    seen = set()
    for edge in graph.edges.values():
        origin = graph.nodes[edge["subject"]]
        target = graph.nodes[edge["target"]]
        if origin["kind"] != "revision" or edge["evidence"]["start"] is None:
            continue
        category = target["attributes"].get("type", target["kind"])
        series = origin["system"]
        relation = edge["relation"]
        coverage[series][f"edges/{relation}/{category}"] += 1
        key = (series, origin["code"], relation, category)
        if key not in seen:
            coverage[series][f"revisions/{relation}/{category}"] += 1
            seen.add(key)
    reachable = defaultdict(set)
    for edge in graph.edges.values():
        origin = graph.nodes[edge["subject"]]
        target = graph.nodes[edge["target"]]
        if origin["kind"] == "ingredient":
            reachable[edge["subject"]].add((edge["relation"], target["system"]))
    link_types = {("has_ingredient_code", "HIRA_INGREDIENT"): "hira_ingredient",
                  ("has_product", "MFDS_ITEM_SEQ"): "mfds_product", ("classified_as", "ATC"): "atc"}
    for edge in graph.edges.values():
        if edge["relation"] != "has_ingredient":
            continue
        origin = graph.nodes[edge["subject"]]
        for link, kind in link_types.items():
            if link in reachable[edge["target"]]:
                key = (origin["system"], origin["code"], kind)
                if key not in seen:
                    coverage[origin["system"]][f"revisions/{kind}"] += 1
                    seen.add(key)
            else:
                unmatched.append({"series": origin["system"], "revision_id": origin["code"],
                                  "kind": kind, "ingredient": graph.nodes[edge["target"]]["code"]})
    return graph, placed, {
        "sources": {"athena": athena.name if athena else None, "snomed": snomed.name if snomed else None,
                    "hira": hira.name if hira else None, "published_hira": published is not None,
                    "mfds": mfds is not None},
        "input_fingerprints": fingerprints, "series": coverage, "absent_core_series": sorted(CORE_SERIES - coverage.keys()),
        "nodes": Counter(row["kind"] for row in graph.nodes.values()),
        "edges": Counter(row["relation"] for row in graph.edges.values()), "llm": llm,
    }, unmatched
