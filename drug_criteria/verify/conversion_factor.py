from drug_criteria.contracts.ledger import ledger_from_json
from drug_criteria.l1.conversion_factor import (
    NOT_LISTED, PROVISO_BASIS_ONLY, SOURCES, UNKNOWN_STATE, assemble, factor_on, ordered, read_editions,
)


CHECKPOINTS = (
    ("2015-190", "20160601", "hospital", "71.0"), ("2015-190", "20160601", "clinic", "76.6"),
    ("2015-190", "20160601", "pharmacy", "77.4"),
    ("2022-276", "20230601", "hospital", "79.7"), ("2022-276", "20230601", "clinic", "92.1"),
    ("2023-271", "20240601", "clinic", "93.6"),
    ("2025-186", "20260601", "hospital", "83.8"), ("2025-186", "20260601", "care_psychiatric_hospital", "84.2"),
    ("2025-186", "20260601", "midwifery", "185.1"),
    ("2026-217", "20270601", "hospital", "84.7"), ("2026-217", "20270601", "korean_medicine", "107.3"),
)
SERVICE_DATE_CHECKS = (
    ("2022-276", "20231231", "clinic", "92.1"), ("2023-271", "20240101", "clinic", "93.6"),
)
MAPPING_CHECKS = (
    ("정신병원", "20091231", "hospital", "63.4"), ("정신병원", "20100131", "hospital", "64.3"),
    ("정신병원", "20210304", "hospital", "77.3"), ("정신병원", "20210305", None, None),
    ("정신병원", "20211229", None, None), ("정신병원", "20211230", None, None),
    ("정신병원", "20220101", "hospital", "78.4"), ("정신병원", "20250101", "care_psychiatric_hospital", "82.5"),
    ("요양병원", "20241231", "hospital", "81.2"), ("요양병원", "20250101", "care_psychiatric_hospital", "82.5"),
    ("요양병원(의료재활시설)", "20241231", "hospital", "81.2"),
    ("요양병원(의료재활시설)", "20250101", "hospital", "82.2"),
    ("요양병원(의료재활시설)", "20270601", "hospital", "84.7"),
    ("한국희귀의약품센터", "20220601", "pharmacy", "94.2"), ("한국희귀·필수의약품센터", "20160601", "pharmacy", "77.4"),
)
def expected_state(edition):
    return {code: (row.value, row.note, ordered(category.institution_types))
            for code, (_, row, category) in edition.rows.items()}


def replay_state(ledger, day):
    state = {}
    for segment in ledger.replay(day):
        values = {field.name: field.value for field in segment.assignments}
        state[segment.key.identity.value] = (values["krw_per_point"], values.get("value_note"),
                                             values["institution_types"])
    return state


def check_chain(editions):
    links = []
    for previous, edition in zip(editions, editions[1:]):
        stated = {(reading.text.prior, reading.text.prior_issued)
                  for attachment, reading in zip(edition.source.attachments, edition.readings)
                  if attachment.role == "notice" and reading.text.prior is not None}
        if stated and stated != {(previous.source.notice, previous.source.issued)}:
            raise ValueError(f"종전 고시 인용이 직전 판과 다릅니다 ({edition.source.notice}: {sorted(stated)}).")
        links.append(dict(notice=edition.source.notice, previous=previous.source.notice,
                          stated_in_attachment=bool(stated)))
    return links


def check_editions(editions):
    rows = []
    last = None
    for index, edition in enumerate(editions):
        ledger = ledger_from_json(**assemble(editions[:index + 1]))
        source = edition.source
        actual = replay_state(ledger, source.effective)
        expected = expected_state(edition) if edition.rows else expected_state(last)
        if actual != expected:
            raise ValueError(f"판 원문과 재생값이 다릅니다 ({source.notice}).")
        if edition.rows:
            last = edition
        rows.append(dict(notice=source.notice, edition_id=source.id, issued=source.issued, effective=source.effective,
                         attachments=[dict(ordinal=attachment.ordinal, role=attachment.role,
                                           factor_tables=len(reading.tables),
                                           rows=sum(map(len, reading.tables)))
                                      for attachment, reading in zip(source.attachments, edition.readings)],
                         category_rows=len(edition.rows)))
    return rows


def check_provisos(editions):
    reviewed = []
    previous = None
    for edition in editions:
        for clause, kind in edition.source.provisos:
            if kind != PROVISO_BASIS_ONLY or previous is None:
                raise ValueError(f"검토 방식이 정해지지 않은 부칙 단서입니다 ({edition.source.notice}).")
            before = {code: set(category.institution_types) for code, (_, _, category) in previous.rows.items()}
            after = {code: set(category.institution_types) for code, (_, _, category) in edition.rows.items()}
            if before != after:
                raise ValueError(f"부칙 단서 시행일 전후로 분류 구성이 달라집니다 ({edition.source.notice}).")
            reviewed.append(dict(notice=edition.source.notice, clause=clause, kind=kind,
                                 previous=previous.source.notice, institution_types_unchanged=True))
        if edition.rows:
            previous = edition
    return reviewed


def expect(results, label):
    failed = [row for row in results if not row["matches"]]
    if failed:
        raise ValueError(f"{label} 기대값과 재생값이 다릅니다 ({failed}).")
    return results


def checkpoint_values(ledger):
    results = []
    for notice, day, code, expected in CHECKPOINTS + SERVICE_DATE_CHECKS:
        actual = factor_on(ledger, day, code=code)
        results.append(dict(notice=notice, day=day, code=code, expected=expected,
                            actual=actual.get("krw_per_point"), actual_notice=actual.get("notice"),
                            matches=(actual.get("krw_per_point"), actual.get("notice")) == (expected, notice)))
    return expect(results, "검증점")


def boundary_states(ledger):
    results = []
    for day, expected in ((ledger.covered_from, "2008-166"), ("20110601", "2010-112"), ("20120601", "2011-158"),
                          ("20081231", None), (ledger.covered_until, None)):
        state = factor_on(ledger, day, code="clinic")
        results.append(dict(day=day, state=state["state"], krw_per_point=state.get("krw_per_point"),
                            notice=state.get("notice"), matches=state.get("notice") == expected
                            and (expected is not None or state["state"] == UNKNOWN_STATE)))
    return expect(results, "적용 구간")


def mapping_states(ledger):
    results = []
    for kind, day, code, value in MAPPING_CHECKS:
        state = factor_on(ledger, day, institution_type=kind)
        results.append(dict(day=day, institution_type=kind, state=state["state"], code=state.get("code"),
                            krw_per_point=state.get("krw_per_point"), notice=state.get("notice"),
                            matches=(state.get("code"), state.get("krw_per_point")) == (code, value)
                            and (code is not None or state["state"] == NOT_LISTED)))
    return expect(results, "기관 유형 대응")


def build_checked_ledger(root, sources=SOURCES):
    editions = read_editions(root, sources)
    data = assemble(editions)
    ledger = ledger_from_json(**data)
    report = dict(editions=check_editions(editions), chain=check_chain(editions),
                  provisos=check_provisos(editions), checkpoints=checkpoint_values(ledger),
                  boundaries=boundary_states(ledger), mapping=mapping_states(ledger),
                  covered_from=ledger.covered_from, covered_until=ledger.covered_until,
                  events=sum(len(edition["events"]) for edition in data["editions"]),
                  unknown_state=UNKNOWN_STATE, not_listed_state=NOT_LISTED)
    return data, report
