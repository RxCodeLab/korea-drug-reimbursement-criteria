from collections import Counter
from datetime import date, timedelta

from drug_criteria.contracts.ledger import ledger_from_json
from drug_criteria.l1.ledger_schedule import replay_days, window_snapshots
from drug_criteria.l1.material_history import JANUARY, build_full_window, build_october_window
from drug_criteria.l1.material_ledger import SOURCES, UNKNOWN_STATE
from drug_criteria.verify.material_measurements import assignment_values, measure_projection
from drug_criteria.verify.material_snapshot import build_checked_ledger


def assert_shared_fields(left, right, first_day, end_day, *, right_snapshots=None, left_snapshots=None):
    changes = set(replay_days(left, first_day, "20201008", "20201009"))
    changes.update(replay_days(right, first_day, "20201008", "20201009"))
    measurements = {}
    current = date.fromisoformat(first_day)
    stop = date.fromisoformat(end_day)
    while current < stop:
        day = current.strftime("%Y%m%d")
        if day in changes:
            left_rows, right_rows = (
                {row.key.identity: row for row in (saved[day].values() if saved else ledger.replay(day, include_ended=True))}
                for ledger, saved in ((left, left_snapshots), (right, right_snapshots))
            )
            if left_rows.keys() != right_rows.keys():
                raise ValueError(f"코드 집합 불일치 ({day}).")
            common = left_rows.keys()
            fields = Counter()
            unconfirmed = Counter()
            for key in common:
                a, b = left_rows[key], right_rows[key]
                if a.status != b.status:
                    raise ValueError(f"공유 코드 시행 상태 불일치 ({day}, {key.value}).")
                a_values, b_values = assignment_values(a), assignment_values(b)
                a_fields = {field.name: field.uncertainty for field in a.assignments}
                b_fields = {field.name: field.uncertainty for field in b.assignments}
                if a_fields != b_fields:
                    raise ValueError(f"확인 필드 집합 또는 불확실성 근거 불일치 ({day}, {key.value}).")
                for field in a_values:
                    if a_values[field] != b_values[field]:
                        raise ValueError(f"공유 코드 필드 불일치 ({day}, {key.value}, {field}).")
                    if a_values[field] == UNKNOWN_STATE:
                        unconfirmed[field] += 1
                    else:
                        fields[field] += 1
            ended = sum(row.status == "ended" for row in right_rows.values())
            current_counts = dict(shared_codes=len(common) - ended, shared_ended_codes=ended,
                                  left_only=0, right_only=0, proved_fields=dict(sorted(fields.items())),
                                  unconfirmed_fields=dict(unconfirmed))
        measurements[day] = current_counts
        current += timedelta(days=1)
    return measurements


def validate_window(root, source, covered_until, excluded_codes, *, october=None, stage_snapshots=None):
    _, notice, _, day, _, _ = source
    reference_date = (date.fromisoformat(covered_until) - timedelta(days=1)).strftime("%Y%m%d")
    if source == SOURCES[1]:
        stage_data, counts = october if october is not None else build_checked_ledger(root)
        data = build_october_window(stage_data)
        ledger = ledger_from_json(**data)
        snapshots = window_snapshots(ledger, "20201008", reference_date)
        crosscheck = assert_shared_fields(ledger_from_json(**stage_data), ledger, day, covered_until,
                                         right_snapshots=snapshots, left_snapshots=stage_snapshots)
        return data, ledger, snapshots, dict(notice=notice, covered_from=day, covered_until=covered_until,
                          source_parsed_rows=counts["editions"][1]["source_rows"],
                          source_parsed_codes=counts["unique_observed_codes"],
                          ambiguous_codes=counts["ambiguous_codes"], field_agreement=crosscheck,
                          comparison_input="shared_stage_1_editions")
    window = build_full_window(root, source, covered_until, excluded_codes)
    data, live = window.ledger, window.operative
    if source == JANUARY:
        manufacturer_rows = live.get("L9011233", ())
        if len(manufacturer_rows) != 1 or manufacturer_rows[0].fields["manufacturer"] != "E-WHA BIOMEDICS":
            raise ValueError("제2020-325호의 제조사 정정이 전체판에서 확인되지 않습니다.")
    ledger = ledger_from_json(**data)
    expected = {code: (group[0].status, group[0].fields) for code, group in live.items() if len(group) == 1}
    snapshots = {}
    for spec in data["editions"]:
        replay_day = spec["effective_date"]
        replayed = {row.key.identity.value: row for row in ledger.replay(replay_day)}
        if {code: (row.status, assignment_values(row)) for code, row in replayed.items()} != expected:
            raise ValueError(f"전체판과 재생 상태가 다릅니다 ({notice}, {replay_day}).")
        snapshots[replay_day] = replayed
    if reference_date not in snapshots:
        snapshots[reference_date] = {row.key.identity.value: row for row in ledger.replay(reference_date)}
    provenance = dict(
        notice=notice, covered_from=day, covered_until=covered_until,
        editions=[{key: value for key, value in spec.items() if key != "events"} for spec in data["editions"]],
        following_full=window.following_full, source_parsed_rows=sum(map(len, window.rows.values())),
        source_parsed_codes=len(window.rows), ambiguous_codes=sorted(window.ambiguous_codes),
        excluded_codes=sorted(excluded_codes),
        future_unproven_codes=sum(
            not live[code] and any(row.status != "deleted" and row.effective > day for row in group)
            for code, group in window.rows.items()
        ),
    )
    return data, ledger, snapshots, provenance


def build_window(root, source, covered_until, excluded_codes, *, october=None):
    data, ledger, snapshots, provenance = validate_window(root, source, covered_until, excluded_codes, october=october)
    return data, {**provenance, **measure_projection(ledger, snapshots, max(snapshots))}
