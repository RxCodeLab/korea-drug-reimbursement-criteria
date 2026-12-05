import json
import sqlite3
from decimal import Decimal

from drug_criteria.ontology.schema import TABLE_FIELD, VERSION, Node, digest


def condition_candidates(database, revision):
    node = Node("revision", revision["series"], revision["revision_id"])
    with sqlite3.connect(database.resolve().as_uri() + "?mode=ro", uri=True) as db:
        if db.execute("PRAGMA user_version").fetchone()[0] != VERSION:
            raise ValueError("온톨로지 데이터베이스를 다시 생성해야 합니다.")
        found = db.execute("SELECT attributes FROM nodes WHERE id = ?", (node.id,)).fetchone()
        if not found or json.loads(found[0]).get("l1_sha256") != digest(revision):
            raise ValueError("온톨로지와 L1 개정본이 일치하지 않습니다.")
        rows = db.execute("""
            SELECT n.code, n.attributes, e.evidence, e.method, c.id, c.system, c.code
            FROM edges e JOIN nodes n ON n.id = e.target
            LEFT JOIN edges k ON k.subject = n.id AND k.relation = 'condition_concept'
            LEFT JOIN nodes c ON c.id = k.target
            WHERE e.subject = ? AND e.relation = 'has_condition'
            ORDER BY json_extract(e.evidence, '$.field'), json_extract(e.evidence, '$.start'), n.code
        """, (node.id,)).fetchall()

        exceptions = {}
        for general, variant in db.execute("""
            SELECT g.code, v.code FROM edges e
            JOIN edges x ON x.subject = e.target AND x.relation = 'lab_exception'
            JOIN nodes g ON g.id = x.subject JOIN nodes v ON v.id = x.target
            WHERE e.subject = ? AND e.relation = 'has_condition'
            ORDER BY v.code
        """, (node.id,)):
            exceptions.setdefault(general, []).append(variant)

    candidates = {}
    for identifier, attrs, evidence, method, concept_id, system, code in rows:
        attrs, evidence = json.loads(attrs), json.loads(evidence)
        start, end = evidence["start"], evidence["end"]
        field = evidence["field"]
        is_table = TABLE_FIELD.fullmatch(field)
        if field == "text":
            text = revision[field]
        elif is_table:
            text = revision
            for part in field.split("."):
                text = text[int(part) if part.isdecimal() else part]
        else:
            continue
        if not 0 <= start < end <= len(text):
            continue
        source = {"revision_id": revision["revision_id"], "start": start, "end": end, "quote": text[start:end]}
        if is_table:
            source.update(field=field, locator=evidence["locator"])
        scope = attrs.get("scope")
        kind = attrs["type"]
        condition = None
        if not is_table and kind != "lab_test" and scope != "negated":
            condition = {"type": kind, "source": source}
            if "threshold" in attrs:
                value = Decimal(attrs["threshold"])
                condition["threshold"] = int(value) if value == value.to_integral_value() else value
                condition["comparator"] = attrs["comparator"]
                if "unit" in attrs:
                    condition["unit"] = attrs["unit"]
            if "context" in attrs:
                condition["context"] = attrs["context"]
            if field := {"lab": "analyte", "prior_therapy": "therapy", "prescriber": "value"}.get(kind):
                condition[field] = code
        candidate = {"l2_condition": identifier, "scope": scope, "method": method, "source": source,
                     "concept": {"id": concept_id, "system": system, "code": code} if concept_id else None,
                     "condition": condition, "requires_target": kind == "duration"}
        if audience := attrs.get("audience"):
            if age := audience.get("age"):
                guard = {"type": "age", **age, "threshold": Decimal(age["threshold"]), "source": source}
            else:
                guard = {"type": "clinical_fact", "name": f'audience:{audience["label"]}',
                         "value": True, "source": source}
            candidate.update(audience=audience["label"], audience_condition=guard)
        if identifier in exceptions:
            candidate["exceptions"] = exceptions[identifier]
        if is_table:
            candidate["attributes"] = attrs
        if identifier in candidates and candidates[identifier] != candidate:
            raise ValueError("온톨로지 조건의 근거가 중복되어 해석할 수 없습니다.")
        candidates[identifier] = candidate
    return candidates


def audience_context(audience, measurement):
    label = f"대상: {audience}"
    return f"{measurement} / {label}" if measurement else label


def lab_with_audience(candidate, context=None):
    condition = candidate["condition"].copy()
    if context is not None:
        condition["context"] = context
    if "audience" in candidate:
        condition["legacy_context"] = audience_context(candidate["audience"], condition.get("context"))
        return {"type": "all", "conditions": [candidate["audience_condition"], condition]}
    return condition


def resolve_condition(node, candidates):
    if not isinstance(node, dict):
        return node
    if "l2_condition" in node:
        identifier = node["l2_condition"]
        candidate = candidates.get(identifier) if isinstance(identifier, str) else None
        if candidate is None or candidate["condition"] is None:
            raise ValueError("이 개정본에서 변환할 수 있는 온톨로지 조건을 지정하세요.")
        condition = candidate["condition"].copy()
        required = {"l2_condition", "target"} if candidate["requires_target"] else {"l2_condition"}
        optional = {"context"} if condition["type"] == "lab" else set()
        if not required <= node.keys() <= required | optional:
            raise ValueError("온톨로지 조건 참조의 속성이 올바르지 않습니다.")
        context = None
        if "context" in node:
            context = node["context"]
            if not isinstance(context, str) or not context.strip():
                raise ValueError("검사 조건의 문맥을 입력하세요.")
            if "audience" in candidate and context == audience_context(candidate["audience"], condition.get("context")):
                context = condition.get("context")
            if "context" in condition and context != condition["context"]:
                raise ValueError("참조 문맥이 원문의 검사 조건과 일치하지 않습니다.")
        if condition["type"] == "lab":
            if exceptions := candidate.get("exceptions"):
                variants = [candidates[key] for key in exceptions]
                default = {
                    "type": "all",
                    "conditions": [
                        *({"type": "not", "condition": variant["audience_condition"]} for variant in variants),
                        lab_with_audience(candidate, context),
                    ],
                }
                return {"type": "any", "conditions": [default, *(lab_with_audience(v, context) for v in variants)]}
            return lab_with_audience(candidate, context)
        if candidate["requires_target"]:
            condition["target"] = node["target"]
        return condition
    if node.get("type") in ("all", "any") and isinstance(node.get("conditions"), list):
        return {**node, "conditions": [resolve_condition(child, candidates) for child in node["conditions"]]}
    if node.get("type") == "not" and "condition" in node:
        return {**node, "condition": resolve_condition(node["condition"], candidates)}
    return node


def resolve_draft(draft, candidates):
    resolved = draft.copy()
    if "when" in draft:
        resolved["when"] = resolve_condition(draft["when"], candidates)
    if isinstance(draft.get("exceptions"), list):
        resolved["exceptions"] = [
            {**entry, "when": resolve_condition(entry["when"], candidates)}
            if isinstance(entry, dict) and "when" in entry else entry
            for entry in draft["exceptions"]
        ]
    return resolved
