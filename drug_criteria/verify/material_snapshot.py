from collections import Counter

from drug_criteria.contracts.ledger import ledger_from_json
from drug_criteria.l1.material_ledger import UNKNOWN_STATE, build_ledger, resolve_fields


def verify_snapshot(data, snapshots, excluded, prices):
    ledger = ledger_from_json(**data)
    measurements = []
    before, after = snapshots
    baseline_day = data["editions"][0]["effective_date"]
    amendment_day = data["editions"][1]["effective_date"]
    for day in (baseline_day, amendment_day, "20201008", "20201009", "20201031"):
        spec, rows = (data["editions"][0], before) if day == baseline_day else (data["editions"][1], after)
        replay = {row.key.identity.value: row for row in ledger.replay(day)}
        expected = {}
        for code, group in rows.items():
            if code in excluded or len(group) != 1:
                continue
            row, = group
            status, fields = row.status, row.fields
            prior = next(iter(before.get(code, ())), None)
            if day >= amendment_day and row.effective > day and prior and prior.operative_at(baseline_day):
                if row.scheduled_end or row.status == "suspended":
                    fields, _, _, _ = resolve_fields(row, prior, amendment_day, prices.get(code, ()))
                    status = prior.status
                elif row.status == "deleted":
                    status, fields = prior.status, prior.fields
                else:
                    continue
            elif not row.operative_at(day):
                continue
            expected[code] = status, fields
        actual = {code: (row.status, {field.name: UNKNOWN_STATE if field.uncertainty else field.value
                                     for field in row.assignments})
                  for code, row in replay.items()}
        if actual != expected:
            raise ValueError(f"공식 목록과 재생값이 다릅니다 ({day}: {sum(actual.get(k) != expected.get(k) for k in actual.keys() | expected.keys())}).")
        measurements.append(dict(notice=spec["notice"], day=day, source_rows=sum(map(len, rows.values())),
                                 snapshot_known=len(expected), replay_status=dict(Counter(r.status for r in replay.values())),
                                 unconfirmed_fields=Counter(field for _, values in expected.values()
                                                           for field, value in values.items() if value == UNKNOWN_STATE),
                                 events=dict(Counter(event["operation"] for event in spec["events"]))))
        if day == amendment_day:
            missing_states = sorted(set(prices) - replay.keys())
            measurements[-1]["fx_coverage"] = dict(
                annex_codes=len(prices), replayed_codes=len(set(prices) & replay.keys()),
                operative_state_withheld=[
                    dict(code=code, operative_state=UNKNOWN_STATE, reason=(
                        "ambiguous_full_rows" if code in excluded else "no_full_or_transition_row"),
                         price_observations=[dict(effective_date=price.date, amount_krw=price.value,
                                                  amount_source=price.value_proof, date_source=price.date_proof)
                                             for price in prices[code]])
                    for code in missing_states
                ],
                price_observation_missing=sum(
                    not any(price.date == amendment_day for price in observations) for observations in prices.values()
                ),
            )
    return measurements


def build_checked_ledger(root, *, audit=None):
    data, snapshots, ambiguous, prices, conflicts = build_ledger(root)
    counts = verify_snapshot(data, snapshots, ambiguous, prices)
    if audit is not None:
        audit.extend(conflicts)
    before, after = snapshots
    return data, dict(editions=counts, ambiguous_codes=sorted(ambiguous),
                      unique_observed_codes=len(before.keys() | after.keys()),
                      field_resolutions=Counter(f"{field}:{details['resolution']}" for row in conflicts
                                                for field, details in row["fields"].items()),
                      unproven_state=UNKNOWN_STATE)
