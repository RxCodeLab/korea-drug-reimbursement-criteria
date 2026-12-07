from collections import Counter, defaultdict
from gzip import compress
from hashlib import sha256
import json

from drug_criteria.l1.ledger_schedule import replay_days
from drug_criteria.l1.material_ledger import UNKNOWN_STATE
from drug_criteria.parsing.material_full import snapshot
from drug_criteria.parsing.material_hira_reference import COMPARE_FIELDS, amendment_rows, fixed_tariff_rows, reference_rows
from drug_criteria.parsing.material_workbook import cell_text


REFERENCE_DATES = {"51614": "20200901", "51641": "20201009"}


def compact(data):
    return json.dumps(data, ensure_ascii=False, separators=(",", ":"), sort_keys=True).encode()


def compare(left, right, comparator):
    left_keys, right_keys = set(left), set(right)
    common = left_keys & right_keys
    differ = Counter()
    changed = 0
    for key in common:
        differences = comparator(left[key], right[key])
        if differences:
            changed += 1
            differ.update(differences)
    return dict(agree=len(common) - changed, differ=changed, only_mohw=len(left_keys - right_keys),
                only_hira=len(right_keys - left_keys), differing_fields=dict(sorted(differ.items())))


def text(value):
    return " ".join(cell_text(value).split())


def values_differ(left, right, fields):
    return [name for name in fields if text(left.get(name)) != text(right.get(name))]


def source_compare(left, right):
    keys = ("status", "effective", *COMPARE_FIELDS, "class_name", "class_code", "coverage_category")
    left_rows = sorted(compact(dict(status=row.status, effective=row.effective, **row.fields)) for row in left)
    right_rows = sorted(compact(dict(status=row.status, effective=row.effective, **row.fields)) for row in right)
    if left_rows == right_rows:
        return []
    if len(left_rows) != len(right_rows):
        return ["row_count"]
    return sorted({field for a, b in zip(left_rows, right_rows, strict=True)
                   for field in values_differ(json.loads(a), json.loads(b), keys)})


def compare_reference(public, private):
    if len(private) != 1:
        return ["multiple_reference_rows"]
    other, = private
    compared = ("status", *(name for name in COMPARE_FIELDS if public.get(name) != UNKNOWN_STATE))
    if other["coverage_category"] is not None:
        compared += ("coverage_category",)
    return values_differ(public, other, compared)


def amendment_check(official, republished):
    checked = compare(amendment_rows(official), amendment_rows(republished),
                      lambda left, right: [] if left == right else ["row_values"])
    return {**checked, "identical_attachment": official.read_bytes() == republished.read_bytes(),
            "comparison_sha256": sha256(republished.read_bytes()).hexdigest()}


def january_fixed_tariff_check(root):
    official = fixed_tariff_rows(root / "fl-160626967", {"name": 1, "amount": 7, "effective": 8}, 3)
    reference = fixed_tariff_rows(root / "53054_4", {"name": 6, "amount": 9, "effective": 2}, 2)
    return compare(official, reference, lambda left, right: values_differ(left, right, left))


def assignment_values(segment):
    return {a.name: UNKNOWN_STATE if a.uncertainty else a.value for a in segment.assignments}


def size_stats(sizes):
    ordered = sorted(sizes)
    return dict(count=len(ordered), total=sum(ordered), p50=ordered[(len(ordered) - 1) // 2],
                p95=ordered[int((len(ordered) - 1) * .95)], maximum=ordered[-1])


def payload_sizes(values):
    raw = [compact(batch) for batch in values]
    return dict(raw_bytes=size_stats(map(len, raw)), gzip_bytes=size_stats(
        len(compress(batch, compresslevel=6, mtime=0)) for batch in raw
    ))


def measure(root, ledger, reference_date):
    comparisons = {}
    days = replay_days(ledger, reference_date)
    snapshots = {day: {r.key.identity.value: r for r in ledger.replay(day, include_ended=True)} for day in days}
    for edition, board, ordinal in zip(ledger.editions, ("51615", "51642"), (1, 1), strict=True):
        official = snapshot(root / ("fl-75985263" if board == "51615" else "fl-79950861"),
                            edition.id, edition.attachments[0].sha256)
        file = root / f"{board}_{ordinal}"
        digest = sha256(file.read_bytes()).hexdigest()
        republished = snapshot(file, board, digest)
        comparisons[f"{edition.notice}_republished"] = {
            **compare(official, republished, source_compare), "official_rows": sum(map(len, official.values())),
            "comparison_sha256": digest, "identical_attachment": digest == edition.attachments[0].sha256,
        }
    for board, day in REFERENCE_DATES.items():
        public = {code: dict(status=row.status, **assignment_values(row))
                  for code, row in snapshots[day].items() if row.status != "ended"}
        comparisons[f"{day}_reference"] = compare(public, reference_rows(root, board, day), compare_reference)
    comparisons["2026-2_delta_to_hira_fixed_tariff_outside_window"] = january_fixed_tariff_check(root)
    comparisons["2026-28_republished_delta_outside_window"] = amendment_check(
        root / "mohw-1488917-5", root / "53077_8"
    )
    comparisons["2026-50_republished_delta_outside_window"] = amendment_check(
        root / "fl-162183915", root / "53090_4"
    )
    return {"comparisons": comparisons, **measure_projection(ledger, snapshots, reference_date)}


def measure_projection(ledger, snapshots, reference_date):
    events = defaultdict(Counter)
    for edition in ledger.editions:
        for event in edition.events:
            events[(event.effective_date or edition.effective_date)[:4]][event.operation] += 1
    history = defaultdict(dict)
    latest = {}
    rows_at_date = snapshots[reference_date]
    codes_by_prefix = defaultdict(list)
    fields = defaultdict(list)
    for _, rows in sorted(snapshots.items()):
        for code, row in rows.items():
            if row.status == "ended":
                continue
            assignment = assignment_values(row)
            current = rows_at_date.get(code)
            state = current.status if current else UNKNOWN_STATE
            name = assignment_values(current).get("name") if current and state != "ended" else assignment.get("name")
            latest[code] = dict(code=code, name=name, aliases=[], area="치료재료", kind="material_product", state=state)
            history[code][row.event_id] = dict(
                start=row.key.valid_from, end=row.key.valid_to, status=row.status,
                fields=assignment, source=[row.evidence.edition_id, row.evidence.sheet, row.evidence.row],
                field_sources={a.name: [a.evidence.edition_id, a.evidence.sheet, a.evidence.row, a.evidence.column]
                               for a in row.assignments},
            )
    for code in sorted(latest):
        codes_by_prefix[code[:2]].append([
            code, "material", "product", [[value["start"], value["end"]] for value in history[code].values()],
        ])
        for value in history[code].values():
            for field, content in value["fields"].items():
                fields[field].append(len(compact(content)))
    subjects = sorted(latest.values(), key=lambda row: row["code"])
    return dict(
        reference_date=reference_date,
        subject_states=Counter(row["state"] for row in subjects),
        yearly_events={year: dict(counts) for year, counts in events.items()},
        replay_days={day: dict(Counter(row.status for row in rows.values() if row.status != "ended"))
                     for day, rows in snapshots.items()},
        unique_replayed_codes=len(subjects),
        history_rows=size_stats(map(len, history.values())),
        field_bytes={name: size_stats(sizes) for name, sizes in sorted(fields.items())},
        projected_bytes=dict(
            exact_prefix_2=payload_sizes(codes_by_prefix.values()),
            exact_prefix_3=payload_sizes(
                group_prefix(codes_by_prefix).values()
            ),
            subject_row=size_stats(len(compact(row)) for row in subjects),
            all_subject_rows=payload_sizes([subjects]),
            details_per_subject=payload_sizes(list(changes.values()) for changes in history.values()),
        ),
        ledger_counts=dict(editions=len(ledger.editions), events=sum(len(e.events) for e in ledger.editions)),
    )


def group_prefix(buckets):
    output = defaultdict(list)
    for rows in buckets.values():
        for row in rows:
            output[row[0][:3]].append(row)
    return output
