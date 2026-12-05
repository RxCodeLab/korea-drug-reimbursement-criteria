"""Evaluate version 1 rules against explicit patient facts."""
import json
import operator
from datetime import date
from decimal import Decimal

OPERATORS = {"lt": operator.lt, "lte": operator.le, "eq": operator.eq,
             "gte": operator.ge, "gt": operator.gt}
MEMBERSHIP = {"diagnosis_code", "diagnosis_text", "concomitant_drug", "prescriber", "institution", "setting"}


def number(value):
    if type(value) in (int, float, Decimal):
        result = Decimal(str(value))
        if result.is_finite():
            return result
    return None


def _schema_check(value, schema, path, definitions):
    """Validate the JSON Schema keywords used by the bundled schema."""
    if "$ref" in schema:
        _schema_check(value, definitions[schema["$ref"].rsplit("/", 1)[-1]], path, definitions)
        return
    if "oneOf" in schema:
        matches = 0
        errors = []
        variants = schema["oneOf"]
        if isinstance(value, dict) and "type" in value:
            variants = [choice for choice in variants
                        if choice["properties"].get("type", {}).get("const") == value["type"]]
        for choice in variants:
            try:
                _schema_check(value, choice, path, definitions)
            except ValueError as error:
                errors.append(str(error))
            else:
                matches += 1
        if matches != 1:
            raise ValueError(errors[0] if len(errors) == 1 else f"{path} 값이 허용된 구조와 일치하지 않습니다.")
        return
    if "const" in schema:
        expected = schema["const"]
        if (number(value) if type(expected) is int else value) != expected:
            raise ValueError(f"{path} 값은 {expected!r}이어야 합니다.")
    kind = schema.get("type")
    numeric = number(value)
    types = {
        "object": isinstance(value, dict), "array": isinstance(value, list), "string": isinstance(value, str),
        "integer": numeric is not None and numeric == numeric.to_integral_value(),
        "number": numeric is not None, "boolean": type(value) is bool,
    }
    if kind and not types[kind]:
        raise ValueError(f"{path} 자료형이 {kind}이어야 합니다.")
    if "enum" in schema and value not in schema["enum"]:
        raise ValueError(f"{path} 값은 {schema['enum']} 중 하나여야 합니다.")
    if kind == "object":
        properties = schema["properties"]
        missing = set(schema["required"]) - value.keys()
        extra = value.keys() - properties.keys()
        if missing or extra:
            raise ValueError(f"{path} 필수 키 누락 {sorted(missing)}, 허용되지 않은 키 {sorted(extra)}")
        for key, child in value.items():
            _schema_check(child, properties[key], f"{path}.{key}", definitions)
    elif kind == "array":
        if len(value) < schema["minItems"]:
            raise ValueError(f"{path}에 항목이 필요합니다.")
        for index, child in enumerate(value):
            _schema_check(child, schema["items"], f"{path}[{index}]", definitions)
    elif kind == "string" and len(value) < schema.get("minLength", 0):
        raise ValueError(f"{path}에 빈 문자열을 사용할 수 없습니다.")
    if numeric is not None and (
        ("minimum" in schema and numeric < schema["minimum"])
        or ("maximum" in schema and numeric > schema["maximum"])
    ):
        raise ValueError(f"{path} 값이 허용 범위를 벗어났습니다.")


def validate_rule(rule, *, schema):
    _schema_check(rule, schema, "$", schema["$defs"])
    priorities = [entry["priority"] for entry in rule.get("exceptions", [])]
    if len(priorities) != len(set(priorities)):
        raise ValueError("예외 우선순위는 규칙 안에서 고유해야 합니다.")


def _spans(node, path="$"):
    if isinstance(node, dict):
        for key, child in node.items():
            if key == "source":
                yield f"{path}.source", child
            else:
                yield from _spans(child, f"{path}.{key}")
    elif isinstance(node, list):
        for index, child in enumerate(node):
            yield from _spans(child, f"{path}[{index}]")


def validate_spans(rule, revision, as_of=None, *, schema):
    """Validate identity, optional service date, and every exact L1 quotation."""
    validate_rule(rule, schema=schema)
    if (rule["item_id"], rule["revision_id"]) != (revision["item_id"], revision["revision_id"]):
        raise ValueError("규칙과 L1 항목 또는 리비전이 일치하지 않습니다.")
    if as_of is not None:
        if len(as_of) != 8 or not as_of.isascii() or not as_of.isdecimal():
            raise ValueError("기준일은 YYYYMMDD 형식이어야 합니다.")
        try:
            date(int(as_of[:4]), int(as_of[4:6]), int(as_of[6:]))
        except ValueError as error:
            raise ValueError("유효한 적용일이 필요합니다.") from error
        start, stop = revision.get("valid_from"), revision.get("valid_to")
        uncertain = revision.get("source", {}).get("unverified_from")
        if (revision.get("status") != "in_force" or not start or as_of < start
                or (stop and as_of >= stop) or (uncertain and as_of >= uncertain)
                or (revision.get("source", {}).get("end_unknown") and not uncertain)):
            raise ValueError("기준일에 이 L1 리비전의 적용을 확인할 수 없습니다.")
    text = revision["text"]
    for path, span in _spans(rule):
        start, end = int(span["start"]), int(span["end"])
        if (span["revision_id"] != rule["revision_id"] or not 0 <= start < end <= len(text)
                or text[start:end] != span["quote"]):
            raise ValueError(f"{path} 인용 또는 문자 범위가 L1 본문과 일치하지 않습니다.")


def _lookup(facts, path):
    value = facts
    for key in path:
        if not isinstance(value, dict):
            return None
        value = value.get(key)
    return value


def checks(node):
    """Yield fact paths, operators and operands for one typed predicate."""
    kind = node["type"]
    if kind in MEMBERSHIP:
        yield (kind, node["value"]), "eq", True
    elif kind == "clinical_fact":
        yield (kind, node["name"]), "eq", node["value"]
    elif kind == "prior_therapy":
        key = (kind, node["therapy"])
        yield (*key, "received"), "eq", True
        for field in ("count", "duration"):
            if field in node:
                spec = node[field]
                path = (*key, field, spec["unit"]) if field == "duration" else (*key, field)
                yield path, spec["comparator"], spec["threshold"]
        for field in ("failed", "result"):
            if field in node:
                yield (*key, field), "eq", node[field]
    elif kind != "unresolved":
        keys = {
            "lab": ("analyte", "context", "unit"), "time_window": ("event", "anchor", "unit"),
            "age": ("unit",), "line_of_therapy": (), "dose": ("target", "unit"),
            "duration": ("target", "unit"), "measurement": ("target", "unit"), "count": ("target",),
        }
        path = (kind, *(node.get(key, "") for key in keys[kind]))
        yield path, node["comparator"], node["threshold"]


def is_discrete(path):
    return path[0] in ("line_of_therapy", "count") or (path[0] == "prior_therapy" and path[-1] == "count")


def _check(facts, path, comparison, expected):
    if path[0] in MEMBERSHIP:
        values = facts.get(path[0])
        actual = path[1] in values if isinstance(values, list) and all(isinstance(v, str) for v in values) else None
    else:
        actual = _lookup(facts, path)
    if type(expected) in (bool, str):
        result = actual == expected if type(actual) is type(expected) else None
    else:
        actual, expected = number(actual), number(expected)
        if actual is not None and is_discrete(path):
            minimum = 1 if path[0] == "line_of_therapy" else 0
            if actual < minimum or actual != actual.to_integral_value():
                actual = None
        result = OPERATORS[comparison](actual, expected) if actual is not None else None
    return result, actual


def _combine(values, decisive):
    if decisive in values:
        return decisive
    return None if None in values else not decisive


def _truth(node, facts, trace, branch):
    kind = node["type"]
    if kind in ("all", "any"):
        value = _combine([_truth(child, facts, trace, branch) for child in node["conditions"]], kind == "any")
    elif kind == "not":
        child = _truth(node["condition"], facts, trace, branch)
        value = None if child is None else not child
    else:
        inputs = []
        for path, comparison, expected in checks(node):
            if kind == "lab" and "legacy_context" in node and _lookup(facts, path) is None:
                path = (*path[:2], node["legacy_context"], path[-1])
            result, actual = _check(facts, path, comparison, expected)
            inputs.append({"path": list(path), "actual": actual, "result": result})
        value = _combine([entry["result"] for entry in inputs], False) if inputs else None
        if node.get("ambiguous"):
            value = None
        trace.append({"branch": branch, "type": kind, "source": node["source"], "result": value,
                      "inputs": inputs, **({"ambiguous": node["ambiguous"]} if node.get("ambiguous") else {})})
    return None if node.get("ambiguous") else value


def _result(outcome, trace, branch, reason=None):
    if outcome and (outcome.get("ambiguous") or any(limit.get("ambiguous") for limit in outcome.get("limits", []))):
        reason = "결과 또는 적용 한도에 검토할 모호성이 있습니다."
        outcome = None
    return {"outcome": outcome, "selected_branch": branch, "reason": reason, "trace": trace}


def evaluate(rule, facts, *, revision=None, as_of=None, schema):
    if revision is None:
        validate_rule(rule, schema=schema)
        if as_of is not None:
            raise ValueError("기준일을 확인하려면 L1 리비전이 필요합니다.")
    else:
        validate_spans(rule, revision, as_of, schema=schema)
    return _evaluate(rule, facts)


def _evaluate(rule, facts):
    if not isinstance(facts, dict):
        raise ValueError("환자 사실은 JSON 객체여야 합니다.")
    trace = []
    branches = sorted(rule.get("exceptions", []), key=lambda entry: entry["priority"], reverse=True)
    for branch in [*branches, rule]:
        priority = branch.get("priority", "main")
        value = _truth(branch["when"], facts, trace, priority)
        if rule.get("ambiguous"):
            return _result(None, trace, priority, rule["ambiguous"])
        if value is None:
            return _result(None, trace, priority, "선행 분기의 적용 여부를 확인할 수 없습니다.")
        if value:
            return _result(branch["outcome"], trace, priority)
    if "otherwise" in rule:
        return _result(rule["otherwise"], trace, "otherwise")
    return _result(None, trace, None, "원문에 대응하는 기본 결과가 없습니다.")


def json_output(value, indent=None):
    """Encode finite Decimal inputs as JSON numbers without rounding."""
    def encode(item, depth):
        if isinstance(item, Decimal):
            return str(item)
        if isinstance(item, (dict, list, tuple)):
            pairs = isinstance(item, dict)
            start, end = ("{", "}") if pairs else ("[", "]")
            children = ([json.dumps(key, ensure_ascii=False) + ": " + encode(child, depth + 1)
                         for key, child in item.items()] if pairs
                        else [encode(child, depth + 1) for child in item])
            if indent and children:
                prefix = " " * (indent * (depth + 1))
                return start + "\n" + prefix + (",\n" + prefix).join(children) + "\n" + " " * (indent * depth) + end
            return start + ", ".join(children) + end
        return json.dumps(item, ensure_ascii=False, allow_nan=False)
    return encode(value, 0)
