"""Align two L3 drafts and replay synthetic boundary cases."""
import html
import re
from collections import defaultdict
from decimal import Decimal, localcontext
from functools import cache
from itertools import chain

from drug_criteria.contracts.text_normalization import normalize_punctuation
from drug_criteria.ontology.aliases import mapping_aliases, normalize_label
from drug_criteria.rules.evaluate import (
    MEMBERSHIP, OPERATORS, _evaluate, checks, is_discrete, json_output, number, validate_spans,
)
from drug_criteria.storage.rule_defaults import l2_mappings, rule_schema

STATUS = {
    "covered": "급여", "not_covered": "비급여", "patient_pays_all": "약값 전액 환자 부담",
    "selective_benefit": "선별급여",
}
LABELS = {
    "diagnosis_code": "진단 코드", "diagnosis_text": "진단명", "lab": "검사",
    "prior_therapy": "선행치료", "age": "연령", "line_of_therapy": "치료 차수",
    "concomitant_drug": "병용약", "prescriber": "처방자", "institution": "기관",
    "setting": "진료 환경", "time_window": "시간 간격", "dose": "투여 용량",
    "duration": "투여 기간", "clinical_fact": "사실", "measurement": "측정값", "count": "횟수",
}
OPERAND = {"lt": "미만", "lte": "이하", "eq": "같음", "gte": "이상", "gt": "초과"}
UNITS = {"hours": "시간", "days": "일", "weeks": "주", "months": "개월", "years": "년"}
WORD = {True: "해당", False: "해당 없음"}
MISSING = "—"
_DEFAULT_SCHEMA = object()


@cache
def _default_aliases():
    return mapping_aliases(l2_mappings(), {})


def _meaning(value):
    if isinstance(value, dict):
        return {key: _meaning(child) for key, child in value.items() if key != "source"}
    if isinstance(value, list):
        return [_meaning(child) for child in value]
    return value


def _quantity(spec):
    unit = spec.get("unit", "")
    return f"{spec['threshold']}{UNITS.get(unit, unit)} {OPERAND[spec['comparator']]}"


def _reading(node):
    kind = node["type"]
    if kind == "unresolved":
        return f"해석 보류 ({node['ambiguous']})"
    prefix = LABELS[kind]
    if kind == "prior_therapy":
        details = [node["therapy"]]
        if "count" in node:
            details.append(f"횟수 {_quantity({**node['count'], 'unit': '회'})}")
        if "duration" in node:
            details.append(f"기간 {_quantity(node['duration'])}")
        if "failed" in node:
            details.append("치료 실패" if node["failed"] else "치료 실패 없음")
        if "result" in node:
            details.append(f"치료 결과 {node['result']}")
        value = ", ".join(details)
    elif kind == "lab":
        value = f"{node['analyte']} {_quantity(node)}"
        if "context" in node:
            value += f" ({node['context']})"
    elif kind == "time_window":
        value = f"{node['anchor']} 기준 {node['event']}까지 {_quantity(node)}"
    elif kind in ("dose", "duration", "measurement", "count"):
        value = f"{node['target']} {_quantity(node)}"
    elif "threshold" in node:
        value = _quantity(node)
    elif kind == "clinical_fact":
        value = f"{node['name']} {WORD[node['value']]}"
    else:
        value = node["value"]
    review = f" (검토 {node['ambiguous']})" if node.get("ambiguous") else ""
    return f"{prefix} {value}{review}"


def _outcome_value(outcome):
    if outcome is None:
        return None
    value = _meaning(outcome)
    if "limits" in value:
        value["limits"] = sorted(value["limits"], key=_stable)
    return value


def _stable(value):
    if isinstance(value, dict):
        return tuple((key, _stable(child)) for key, child in sorted(value.items()))
    if isinstance(value, list):
        return tuple(map(_stable, value))
    if type(value) is bool:
        return str(value)
    return value


def _outcome_reading(outcome, missing=MISSING):
    if outcome is None:
        return missing
    reading = STATUS.get(outcome.get("status"), "판정 보류")
    if "rate" in outcome:
        reading += f" (본인부담 {outcome['rate']}%)"
    for limit in _outcome_value(outcome).get("limits", []):
        kind = LABELS[limit["kind"]]
        review = f" (검토 {limit['ambiguous']})" if limit.get("ambiguous") else ""
        reading += f", {limit['target']} {kind} {_quantity(limit)}{review}"
    if outcome.get("ambiguous"):
        reading += f" (검토 {outcome['ambiguous']})"
    return reading


def _leaves(node):
    kind = node["type"]
    if kind in ("all", "any"):
        yield from chain.from_iterable(_leaves(child) for child in node["conditions"])
    elif kind == "not":
        yield from _leaves(node["condition"])
    else:
        yield node


def _branches(rule):
    return [("기본", rule), *((f"예외 {entry['priority']}", entry)
                             for entry in sorted(rule.get("exceptions", []), key=lambda e: e["priority"], reverse=True))]


def _overlap(left, right):
    intersect = min(left["end"], right["end"]) - max(left["start"], right["start"])
    return max(0, intersect)


def _align(left, right, score):
    edges = []
    for i, a in enumerate(left):
        for j, b in enumerate(right):
            weights = score(a, b)
            if weights is not None:
                edges.append((weights, i, j))
    edges.sort(key=lambda edge: edge[0], reverse=True)
    equivalent = defaultdict(list)
    for weights, i, j in edges:
        if weights[0]:
            equivalent[i].append(j)
    assigned = {}

    def match_equal(i, seen):
        for j in equivalent[i]:
            if j in seen:
                continue
            seen.add(j)
            if j not in assigned or match_equal(assigned[j], seen):
                assigned[j] = i
                return True
        return False

    for i in equivalent:
        match_equal(i, set())

    matches = {i: j for j, i in assigned.items()}
    remaining_right = set(range(len(right))) - assigned.keys()
    for _, i, j in edges:
        if i not in matches and j in remaining_right:
            matches[i] = j
            remaining_right.remove(j)
    return [(a, right[matches[i]] if i in matches else None) for i, a in enumerate(left)] + [
        (None, right[j]) for j in sorted(remaining_right)
    ]


def _span_order(span):
    return span["start"], span["end"]


def _predicate(node, aliases):
    meaning = _meaning(node)
    fields = {
        "lab": ("analyte", "lab_analyte"),
        "diagnosis_code": ("value", "diagnosis_code"),
        "concomitant_drug": ("value", "ingredient"),
        "prior_therapy": ("therapy", "ingredient"),
        "clinical_fact": ("name", "clinical_fact"),
    }
    if node["type"] in fields:
        field, kind = fields[node["type"]]
        label = normalize_label(node[field])
        meaning[field] = aliases.get(kind, {}).get(label, label)
    return meaning


def _normalized_spans(text):
    offsets = [0]
    length = 0
    previous_space = False
    for char in normalize_punctuation(text):
        space = char.isspace()
        length += not space or not previous_space
        offsets.append(length)
        previous_space = space

    def span(source):
        start, end = _span_order(source)
        while start < end and text[start].isspace():
            start += 1
        while start < end and text[end - 1].isspace():
            end -= 1
        return {"start": offsets[start], "end": offsets[end]}

    return span


def _group_leaves(branches, meanings, span):
    groups = defaultdict(list)
    for _, branch in branches:
        for leaf in _leaves(branch["when"]):
            groups[_stable(meanings[id(leaf)]), _span_order(span(leaf["source"]))].append(leaf)
    return sorted(groups.values(), key=lambda group: (_span_order(group[0]["source"]), _reading(group[0])))


def _leaf_score(a, b, meanings, span):
    left, right = span(a[0]["source"]), span(b[0]["source"])
    overlap = _overlap(left, right)
    if a[0]["type"] != b[0]["type"] or not overlap:
        return None
    tests_a, tests_b = ([(op, value) for _, op, value in checks(group[0])] for group in (a, b))
    return (meanings[id(a[0])] == meanings[id(b[0])],
            tests_a == tests_b,
            left == right,
            overlap / (max(left["end"], right["end"]) - min(left["start"], right["start"])),
            overlap)


def _tree(node, identities):
    kind = node["type"]
    if kind in ("all", "any"):
        children = []
        for child in node["conditions"]:
            tree = _tree(child, identities)
            children.extend(tree[1] if tree[0] == kind else [tree])
        children = tuple(sorted(set(children)))
        result = children[0] if len(children) == 1 else (kind, children)
    elif kind == "not":
        child = _tree(node["condition"], identities)
        result = child[1] if child[0] == "not" else ("not", child)
    else:
        return ("leaf", identities[id(node)])
    if node.get("ambiguous"):
        return ("review", result, node["ambiguous"])
    return result


def _logic(tree):
    kind = tree[0]
    if kind == "leaf":
        return f"조건 {tree[1]}"
    if kind == "not":
        return f"부정({_logic(tree[1])})"
    if kind == "review":
        return f"{_logic(tree[1])} (검토 {tree[2]})"
    separator = " 그리고 " if kind == "all" else " 또는 "
    return "(" + separator.join(map(_logic, tree[1])) + ")"


def _quotes(sources):
    return "\n".join(dict.fromkeys(span["quote"] for span in sorted(sources, key=_span_order)))


def _outcome_sources(outcome):
    if outcome:
        yield outcome["source"]
        yield from (limit["source"] for limit in outcome.get("limits", []))


def _exception_outcomes(branches):
    groups = defaultdict(list)
    for name, branch in branches[1:]:
        groups[_stable(_outcome_value(branch["outcome"]))].append((name, branch))
    return list(groups.values())


def _exception_score(a, b, identities):
    a_ids, b_ids = ({identities[id(node)] for _, branch in group for node in _leaves(branch["when"])}
                    for group in (a, b))
    shared = len(a_ids & b_ids)
    outcomes_a = [branch["outcome"] for _, branch in a]
    outcomes_b = [branch["outcome"] for _, branch in b]
    overlap = max(_overlap(x["source"], y["source"]) for x in outcomes_a for y in outcomes_b)
    same = _outcome_value(outcomes_a[0]) == _outcome_value(outcomes_b[0])
    if same or shared or overlap:
        return same, a_ids == b_ids, overlap, shared
    return None


def _sentence_spans(text):
    start = 0
    for boundary in re.finditer(r"\n+|[.!?。！？](?=\s|$)", text):
        end = boundary.end()
        if text[start:end].strip():
            yield {"start": start, "end": end, "quote": text[start:end].strip()}
        start = end
    if text[start:].strip():
        yield {"start": start, "end": len(text), "quote": text[start:].strip()}


def _proposal_tags(proposals, aliases, meanings, left_leaves, right_leaves, span):
    tags = defaultdict(set)
    left, right = ([group[0] for group in groups] for groups in (left_leaves, right_leaves))
    for kind, name, target in proposals:
        names = aliases.get(kind, {})
        target_name = normalize_label(target)
        proposed = {**aliases, kind: {**names, normalize_label(name): names.get(target_name, target_name)}}
        revised = {id(node): _predicate(node, proposed) for node in chain(left, right)}
        for a in left:
            for b in right:
                if (meanings[id(a)] != meanings[id(b)] and revised[id(a)] == revised[id(b)]
                        and _overlap(span(a["source"]), span(b["source"]))):
                    label = f"별칭 후보: {name} ↔ {target} (사용자 확인 전)"
                    tags[id(a)].add(label)
                    tags[id(b)].add(label)
    return tags


def _rows(left, right, revision, aliases, proposals):
    left_branches, right_branches = _branches(left), _branches(right)
    span = _normalized_spans(revision["text"])
    meanings = {id(leaf): _predicate(leaf, aliases)
                for _, branch in chain(left_branches, right_branches) for leaf in _leaves(branch["when"])}
    left_leaves, right_leaves = (_group_leaves(branches, meanings, span)
                                 for branches in (left_branches, right_branches))
    proposal_tags = _proposal_tags(proposals, aliases, meanings, left_leaves, right_leaves, span)
    rows, identities = [], {}
    sentences = list(_sentence_spans(revision["text"]))
    missing = defaultdict(lambda: ([], []))

    def row(label, sources, a, b, same):
        rows.append((same, (label, _quotes(sources), a, b)))

    for index, (a, b) in enumerate(_align(left_leaves, right_leaves,
                                         lambda a, b: _leaf_score(a, b, meanings, span)), 1):
        sources = [node["source"] for node in chain(a or (), b or ())]
        for node in chain(a or (), b or ()):
            identities[id(node)] = index
        tags = sorted({tag for group in (a, b) if group for tag in proposal_tags.get(id(group[0]), ())})
        if not (a and b):
            sentence = max(range(len(sentences)), key=lambda i: _overlap(sentences[i], sources[0]), default=0)
            missing[sentence][0 if a else 1].append((index, sources, _reading((a or b)[0]), tags))
            continue
        same = meanings[id(a[0])] == meanings[id(b[0])]
        label = f"조건 {index}"
        if same and len({_span_order(source) for source in sources}) > 1:
            label += " (같은 뜻, 인용 범위 다름)"
        row("\n".join([label, *tags]) if not same else label, sources, _reading(a[0]), _reading(b[0]), same)

    for sentence, sides in sorted(missing.items()):
        indices = sorted(index for side in sides for index, _, _, _ in side)
        label = "한쪽만 있음 (조건 " + ", ".join(map(str, indices)) + ")"
        readings = ["\n".join(f"조건 {index} · {reading}" for index, _, reading, _ in side) or MISSING
                    for side in sides]
        sources = [source for side in sides for _, quotes, _, _ in side for source in quotes]
        tags = sorted({tag for side in sides for _, _, _, labels in side for tag in labels})
        row("\n".join([label, *tags]), sources, *readings, False)

    branch_lists = (left_branches, right_branches)
    trees = [tuple(_tree(branch["when"], identities) for _, branch in branches) for branches in branch_lists]
    same = trees[0] == trees[1]
    readings = ["\n".join(f"{name}: {_logic(tree)}" for (name, _), tree in zip(branches, side))
                for branches, side in zip(branch_lists, trees)]
    sources = [node["source"] for _, branch in chain(*branch_lists) for node in _leaves(branch["when"])]
    row("조건 구조", [] if same else sources, *readings, same)

    _add_outcome_row(row, "기본 결과", [left["outcome"]], [right["outcome"]])
    pairs = _align(*map(_exception_outcomes, branch_lists),
                   lambda a, b: _exception_score(a, b, identities))
    for a, b in pairs:
        name = " / ".join(f"{side} " + ", ".join(name for name, _ in group)
                          for side, group in (("A", a), ("B", b)) if group)
        _add_outcome_row(row, name + " 결과", *([branch["outcome"] for _, branch in (group or ())]
                                               for group in (a, b)))
    if "otherwise" in left or "otherwise" in right:
        _add_outcome_row(row, "그 외 결과", [left.get("otherwise")], [right.get("otherwise")])
    if "ambiguous" in left or "ambiguous" in right:
        row("항목 전체 검토", [], left.get("ambiguous", MISSING), right.get("ambiguous", MISSING),
            left.get("ambiguous") == right.get("ambiguous"))
    return rows


def _add_outcome_row(row, name, a, b):
    left, right = (outcomes[0] if outcomes else None for outcomes in (a, b))
    same = _outcome_value(left) == _outcome_value(right)
    row(name, [source for outcome in chain(a, b) for source in _outcome_sources(outcome)],
        _outcome_reading(left), _outcome_reading(right), same)


def _near(path, threshold):
    threshold = number(threshold)
    with localcontext() as context:
        context.prec = max(30, len(threshold.as_tuple().digits) + 2)
        exponent = 0 if is_discrete(path) else min(-2, threshold.normalize().as_tuple().exponent - 1)
        context.prec = max(context.prec, threshold.adjusted() - exponent + 3)
        step = Decimal(1).scaleb(exponent)
        return threshold - step, threshold, threshold + step


def _candidate_values(rules):
    candidates = defaultdict(set)
    for rule in rules:
        for _, branch in _branches(rule):
            for node in _leaves(branch["when"]):
                for path, _, expected in checks(node):
                    if number(expected) is not None:
                        candidates[path].update(_near(path, expected))
                    elif type(expected) is bool:
                        candidates[path].update((True, False))
                    else:
                        candidates[path].add(expected)
    for values in candidates.values():
        if values and isinstance(next(iter(values)), str):
            other = "기타"
            while other in values:
                other += "_"
            values.add(other)
    return {path: sorted(options) for path, options in candidates.items()}


def _goal_order(node):
    kind = node["type"]
    if kind in ("all", "any"):
        return kind, tuple(sorted(map(_goal_order, node["conditions"])))
    if kind == "not":
        return kind, _goal_order(node["condition"])
    return kind, _span_order(node["source"]), _reading(node)


def _goal_options(node, wanted, ignored, focus):
    if node.get("ambiguous"):
        return []
    kind = node["type"]
    if kind == "not":
        return [[(node["condition"], not wanted)]]
    if kind in ("all", "any"):
        children = [(child, wanted) for child in sorted(node["conditions"], key=_goal_order)]
        if (kind == "all") == wanted:
            return [children]
        return [[child] for child in sorted(children, key=lambda pair: not any(
            leaf is focus for leaf in _leaves(pair[0])
        ))]
    tests = [(path, comparator, expected, wanted) for path, comparator, expected in checks(node)
             if path != ignored]
    return [tests] if wanted else [[test] for test in tests] or [[]]


def _witness(goals, target, candidates, focus):
    """Find one compatible context with the boundary field free to vary."""
    attempts = 0

    def visit(pending, domains):
        nonlocal attempts
        attempts += 1
        if attempts > 2000:
            return None
        if not pending:
            return {path: values[0] for path, values in domains.items()}
        goal, *rest = pending
        if len(goal) == 2:
            for option in _goal_options(*goal, target, focus):
                found = visit(option + rest, domains)
                if found is not None:
                    return found
            return None
        path, comparator, expected, wanted = goal
        expected = number(expected) if number(expected) is not None else expected
        options = [value for value in domains.get(path, candidates[path])
                   if OPERATORS[comparator](value, expected) == wanted]
        if options:
            return visit(rest, {**domains, path: options})
        return None

    return visit(goals, {})


def _facts(values):
    facts = {}
    for (kind, *keys), value in sorted(values.items()):
        if kind in MEMBERSHIP:
            matching = facts.setdefault(kind, [])
            if value:
                matching.append(keys[0])
        elif keys:
            parent = facts.setdefault(kind, {})
            for key in keys[:-1]:
                parent = parent.setdefault(key, {})
            parent[keys[-1]] = value
        else:
            facts[kind] = value
    return facts


def boundary_cases(left, right):
    """Probe every distinct numeric threshold with both drafts on identical facts."""
    rules = (left, right)
    candidates = _candidate_values(rules)
    targets = defaultdict(list)
    for draft, rule in zip(("A", "B"), rules):
        preceding = []
        main, *exceptions = _branches(rule)
        for branch_name, branch in [*exceptions, main]:
            goals = [(branch["when"], True), *preceding]
            for leaf in _leaves(branch["when"]):
                for path, _, threshold in checks(leaf):
                    if number(threshold) is not None:
                        targets[path, number(threshold)].append((draft, branch_name, goals, leaf))
            preceding = [*preceding, (branch["when"], False)]

    cases = []
    for (path, threshold), origins in sorted(targets.items()):
        contexts = {}
        for draft, branch, goals, focus in origins:
            witness = _witness(goals, path, candidates, focus)
            encoded = json_output(_facts(witness or {}))
            if encoded not in contexts:
                contexts[encoded] = (witness or {}, [])
            contexts[encoded][1].append(f"{draft} {branch}" + (" (주변 조건 미확보)" if witness is None else ""))
        for baseline, labels in contexts.values():
            context = ", ".join(dict.fromkeys(labels))
            for position, value in zip(("직전", "정확히", "직후"), _near(path, threshold)):
                facts = _facts({**baseline, path: value})
                a, b = (_evaluate(rule, facts)["outcome"] for rule in rules)
                cases.append({"path": path, "threshold": threshold, "position": position, "value": value,
                              "context": context, "facts": facts, "a": a, "b": b,
                              "different": _outcome_value(a) != _outcome_value(b)})
    return cases


def _cell(value):
    escaped = html.escape(str(value), quote=False)
    for char in r"\|*_[]`":
        escaped = escaped.replace(char, f"&#{ord(char)};")
    return escaped.replace("\n", "<br>").replace("\r", "&#13;")


def _table(headers, rows):
    return ["| " + " | ".join(map(_cell, row)) + " |" for row in
            (headers, ["---"] * len(headers), *rows)]


def compare(left, right, revision, *, schema=_DEFAULT_SCHEMA, aliases=None, proposals=(), as_of=None):
    """Return a Korean Markdown report for two drafts of one exact revision."""
    if schema is _DEFAULT_SCHEMA:
        schema = rule_schema()
    validate_spans(left, revision, as_of, schema=schema)
    validate_spans(right, revision, as_of, schema=schema)
    rows = _rows(left, right, revision, _default_aliases() if aliases is None else aliases, proposals)
    agreed = [row for same, row in rows if same]
    disputed = [row for same, row in rows if not same]
    cases = boundary_cases(left, right)
    differing = [case for case in cases if case["different"]]
    pending = sum(case["a"] is None and case["b"] is None for case in cases)
    headers = ("검토 항목", "L1 원문", "초안 A", "초안 B")
    lines = [
        "# 급여 기준 초안 비교", "",
        f"항목 {_cell(left['item_id'])} · 리비전 {_cell(left['revision_id'])}", "",
        f"일치 {len(agreed)}건 · 검토 {len(disputed)}건", "", "## 불일치 및 명시된 모호성", "",
    ]
    lines.extend(_table(headers, disputed) if disputed else ["검토 항목 없음"])
    lines.extend(["", "<details>", f"<summary>일치 항목 {len(agreed)}건</summary>", ""])
    lines.extend(_table(headers, agreed) if agreed else ["일치 항목 없음"])
    lines.extend(["", "</details>", "", "## 수치 경계에서 결과가 다른 사례", "",
                  f"합성 사례 {len(cases)}건 · 결과 차이 {len(differing)}건 · 양쪽 판정 보류 {pending}건", ""])
    boundary_rows = [
        (" / ".join(filter(None, (LABELS[case["path"][0]], *case["path"][1:]))),
         f"{case['threshold']} {case['position']} ({case['value']})", case["context"],
         json_output(case["facts"]), _outcome_reading(case["a"], "판정 보류"),
         _outcome_reading(case["b"], "판정 보류"))
        for case in differing
    ]
    boundary_headers = ("검사 대상", "경계 입력", "주변 조건", "환자 사실 JSON", "초안 A 결과", "초안 B 결과")
    lines.extend(_table(boundary_headers, boundary_rows) if differing else ["결과 차이 없음"])
    return "\n".join(lines) + "\n"
