from collections import Counter, defaultdict

from drug_criteria.parsing.material_december_annex import parse_annex
from drug_criteria.parsing.material_hira_reference import COMPARE_FIELDS, current_reference_rows
from drug_criteria.parsing.material_workbook import cell_text
from drug_criteria.verify.material_measurements import compact, compare, size_stats, values_differ


DAY = '20261207'
ANNEXES = {
    '2026-240': ('mohw-1492664-3', {1: ('new','covered'), 2: ('new','noncovered'), 4: ('new','partial_copayment'), 5: ('change',None), 6: ('suspension',None)}),
    '2026-245': ('mohw-1492730-3', {1: ('change','partial_copayment')}),
}
OFFICIAL_HASHES = {
    "mohw-1492664-3": "6fbe1440337c13c8a267254043e2c783f74344d04c4a3e4f07f1651be51dd0ba",
    "mohw-1492730-3": "9b409dcaf0801e76d25f5d328d1c98cdc4b8bc6a7644ca8eda3529c8e3c5a774",
}


HIRA_FILES = ('53233_1','53233_3','53233_4')


def annex_as_of(parsed, day):
    codes, unrecognized, _ = parsed
    counts = defaultdict(Counter, {number: tally.copy() for number, tally in unrecognized.items()})
    included = defaultdict(list)
    for code, rows in codes.items():
        for row in rows:
            counted = counts[row["annex"]]
            counted["source_rows"] += 1
            if row["effective"] <= day:
                included[code].append(row)
            else:
                counted["deferred"] += 1
    return included, counts


def matching(public_rows, reference):
    differences = set()
    for public in public_rows:
        fields = ('name', 'status')
        expected = dict(public, status='suspended' if public['operation']=='suspension' else 'active')
        if public['operation'] != 'suspension':
            fields = ('status', *COMPARE_FIELDS)
        if public['category']:
            fields += ('category',)
        if public['rate']:
            fields += ('rate',)
        differences.update(values_differ(expected, reference, fields))
    return sorted(differences)

def republished_compare(left,right):
    fields = ('operation','effective','category',*COMPARE_FIELDS)
    clean = lambda rows: sorted(tuple(' '.join(cell_text(row.get(k)).split()) for k in fields) for row in rows)
    if clean(left)==clean(right):
        return []
    return ['rows']

def compare_current(official, reference, future, deleted, scheduled, *, audit, day=DAY):
    required_scopes = {}
    for code, rows in official.items():
        scopes = {"off_label" if row["category"] == "off_label" else "ordinary"
                  for row in rows if row["category"]}
        if len(scopes) == 1:
            required_scopes[code], = scopes
    operative = {}
    conflicts = set()
    other_scope_reference = set()
    unknown_scope = {code for code, rows in deleted.items()
                     if any(scope not in {"ordinary", "off_label"} and date <= day for scope, date in rows)}
    superseded = set()
    fields = ("status", "category", "rate", *COMPARE_FIELDS)
    for code, rows in reference.items():
        deletions = {}
        for scope, date in deleted.get(code, ()):
            if date <= day:
                deletions[scope] = max(date, deletions.get(scope, ""))
        if code in unknown_scope:
            continue
        scope = required_scopes.get(code)
        if scope is not None:
            rows = [row for row in rows if row["scope"] == scope]
            if not rows:
                other_scope_reference.add(code)
                continue
        current = [row for row in rows if row["effective"] >= deletions.get(row["scope"], "")]
        if not current:
            superseded.add(code)
        elif any(row["effective"] == deletions.get(row["scope"]) for row in current) or any(
                values_differ(current[0], row, fields) for row in current[1:]):
            conflicts.add(code)
        else:
            operative[code] = current[0]
    result = compare(official, operative, matching)
    conflicting = official.keys() & conflicts
    unknown_scope = official.keys() & unknown_scope
    superseded = official.keys() & superseded
    remaining = official.keys() - operative.keys() - conflicting - superseded - unknown_scope
    scoped_future = {code: [row for row in future.get(code, ())
                            if code not in required_scopes or row.scope == required_scopes[code]]
                     for code in remaining}
    future_rows = {code for code, rows in scoped_future.items() if rows}
    deleted_rows = {code for code in remaining if any(
        code not in required_scopes or scope == required_scopes[code] or scope not in {"ordinary", "off_label"}
        for scope, _ in deleted.get(code, ())
    )}
    other_scope_rows = {code for code in remaining & required_scopes.keys() if any(
        row.scope != required_scopes[code] for row in future.get(code, ())
    ) or any(scope != required_scopes[code] for scope, _ in deleted.get(code, ()))}
    missing_scope = ((other_scope_reference | other_scope_rows) & remaining) - future_rows - deleted_rows
    future_only = future_rows - deleted_rows
    confirmed = {code for code in future_only if all(
        row.status == "suspended" and row.date in scheduled.get(code, ()) for row in scoped_future[code]
    )}
    if audit is not None:
        audit.extend({"code": code,
                      "reference_states": [(row.status, row.date) for row in future.get(code, ())] + list(deleted.get(code, ())),
                      "official_suspension": code in confirmed,
                      **({"future_reference_assignments": [row._asdict() for row in future[code]]}
                         if code in future else {})}
                     for code in sorted(remaining | conflicting | superseded | unknown_scope))
    result.pop("only_mohw")
    return {**result, "conflicting_reference_rows": len(conflicting),
            "unknown_deletion_scope_conflicts": len(unknown_scope),
            "reference_rows_superseded_by_deletion": len(superseded),
            "future_reference_row_only": len(future_only),
            "deleted_reference_row_only": len(deleted_rows - future_rows),
            "future_and_deleted_reference_rows": len(future_rows & deleted_rows),
            "future_suspension_confirmed_in_annex": len(confirmed),
            "no_reference_row": len(remaining - future_rows - deleted_rows - missing_scope),
            "missing_required_scope": len(missing_scope)}


def build_current(root, audit):
    private, future, deleted, reference_hashes = current_reference_rows(root, HIRA_FILES, DAY)
    current = {}
    newer = {}
    _, first_rules = ANNEXES["2026-240"]
    parsed = {notice: parse_annex(root / filename, rules, expected_hash=OFFICIAL_HASHES[filename])
              for notice, (filename, rules) in ANNEXES.items()}
    official = parsed["2026-240"][0]
    scheduled = {code: {row["effective"] for row in rows
                       if row["operation"] == "suspension" and row["effective"] > DAY}
                 for code, rows in official.items()}
    for notice, workbook in parsed.items():
        observed, counts = annex_as_of(workbook, DAY)
        current[notice] = dict(
            workbook_sha256=workbook[2], counts=counts, unique_codes=len(observed),
            rows=sum(map(len, observed.values())),
            hira_master=compare_current(observed, private, future, deleted, scheduled, audit=None),
        )
        newer.update(observed)
    reference, _, reference_hashes["53234_7"] = parse_annex(root / "53234_7", first_rules)
    field_values = {name: size_stats(len(compact(str(row[name]).strip() if row[name] is not None else None))
                                    for rows in newer.values() for row in rows) for name in COMPARE_FIELDS}
    return dict(day=DAY, editions=current, effective_union_codes=len(newer), public_field_value_bytes=field_values,
                interval_measurement=None, shard_projection=None,
                effective_union_hira_master=compare_current(newer, private, future, deleted, scheduled, audit=audit),
                republished_2026_240=compare(official, reference, republished_compare),
                reference_hashes=reference_hashes)
