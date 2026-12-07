from collections import defaultdict

from drug_criteria.contracts.ledger import ledger_from_json
from drug_criteria.l1.copay_exception import (
    ANNEX_ROWS, NOT_LISTED, SOURCES, STALE_ANNEXES, TRANSITIONAL_LEVEL, UNKNOWN_STATE, assemble, exception_on,
    key_text, read_editions, values,
)
from drug_criteria.l1.copay_exception_sources import DIRECTIVES


CHECKPOINTS = (
    ("2009-89", "20091130", "V193", "중증질환|occurrence:1", "copay_rate", "10"),
    ("2009-208", "20091201", "V193", "중증질환|occurrence:1", "copay_rate", "5"),
    ("2009-89", "20091201", "V191", "중증질환|occurrence:1", "copay_rate", "10"),
    ("2009-239", "20100101", "V191", "중증질환|occurrence:1", "copay_rate", "5"),
    ("2010-46", "20100701", "V247", "중증질환|occurrence:1", "registration_period", "등록일부터 1년"),
    ("2011-86", "20111001", "V252", "약국 본인부담률|kcd:K58.0~K58.9", "pharmacy_rate_tertiary_hospital", "50"),
    ("2011-86", "20111001", "V252", "약국 본인부담률|kcd:K58.0~K58.9", "pharmacy_rate_general_hospital", "40"),
    ("2009-184", "20141231", "희귀난치성질환", "희귀난치성질환", "registration_exceptions", None),
    ("2014-177", "20150101", "희귀난치성질환", "희귀난치성질환", "registration_exceptions",
     "결핵(A15~A19): 등록일부터 2년"),
    ("2009-89", "20150131", "V192", "중증질환|occurrence:1", "registration_period", "최대 30일"),
    ("2015-2", "20150201", "V192", "중증질환|occurrence:1", "registration_period", "최대 30일; 최대 60일"),
    ("2015-197", "20151201", "V269", "희귀난치성질환|kcd:Q21.2~Q21.4", "listed_codes", "Q21.2~Q21.4"),
    ("2015-197", "20160301", "희귀난치성질환", "희귀난치성질환", "registration_exceptions",
     "결핵(A15~A19): 등록일부터 2년; 상세불명희귀질환: 등록일부터 1년"),
    ("2016-117", "20160701", "V000", "결핵|occurrence:1", "copay_rate", "0"),
    ("2018-255", "20190101", "V001", "중증난치질환|kcd:", "copay_rate", "10"),
    ("2020-188", "20200901", "V301", "가정형 호스피스|occurrence:1", "copay_rate", None),
    ("2021-170", "20210701", "V010", "잠복결핵|occurrence:1", "copay_rate", "0"),
    ("2018-255", "20261130", "V009", "희귀질환|kcd:D66|name:유전성제8인자결핍", "copay_rate", "10"),
    ("2026-243", "20261201", "V009", "희귀질환|kcd:D66|name:유전성제8인자결핍", "copay_rate", "7"),
    ("2026-243", "20261201", "V231", "가정간호|occurrence:1", "copay_rate", None),
    ("2015-226", "20160101", "희귀난치성질환", "희귀난치성질환", "registration_excluded",
     "인체면역결핍바이러스병(B20~B24)"),
    ("2018-255", "20200101", "희귀질환", "희귀질환", "registration_exceptions", "상세불명희귀질환: 등록일부터 1년"),
    ("2018-224", "20181101", "약국 본인부담률", "약국 본인부담률", "exclusion_code", "V100"),
    ("2020-188", "20261201", "V304", "가정형 호스피스|occurrence:1", "registration_period", "5년 (기산일 명시 없음)"),
)
PRESENCE_CHECKS = (
    ("20100630", "V247", "중증질환|occurrence:1", False), ("20100701", "V247", "중증질환|occurrence:1", True),
    ("20110930", "V252", "약국 본인부담률|kcd:K58.0~K58.9", False),
    ("20151130", "V269", "희귀난치성질환|kcd:Q21.2~Q21.4", False),
    ("20151201", "V269", "희귀난치성질환|kcd:Q21.2~Q21.4", True),
    ("20160229", "V900", "희귀난치성질환|kcd:", False), ("20160301", "V900", "희귀난치성질환|kcd:", True),
    ("20181231", "V246", "희귀난치성질환|kcd:A15~A19", True), ("20190101", "V246", "희귀난치성질환|kcd:A15~A19", False),
    ("20160630", "V000", "결핵|occurrence:1", False),
    ("20181231", "V001", "희귀난치성질환|kcd:", True), ("20190101", "V001", "희귀난치성질환|kcd:", False),
    ("20181231", "V001", "중증난치질환|kcd:", False), ("20190101", "V001", "중증난치질환|kcd:", True),
    ("20200831", "V027", "외래|occurrence:1", True), ("20200901", "V027", "외래|occurrence:1", False),
    ("20200831", "V301", "가정형 호스피스|occurrence:1", False),
    ("20210630", "V010", "잠복결핵|occurrence:1", False),
    ("20181031", "V100", "약국 본인부담률|exclusion", False), ("20181101", "V100", "약국 본인부담률|exclusion", True),
)
SNAPSHOT_REASONS = ("later_issue", "future_content", "proviso", "carried", "stale_table")
ARTICLE_OF = {"외래": "1", "가정간호": "2", "가정형 호스피스": "2의2", "중증질환": "4", "희귀난치성질환": "5", "희귀질환": "5",
              "중증난치질환": "5", "결핵": "5의2", "잠복결핵": "5의2", "약국 본인부담률": "6"}
ARTICLE_FIELDS = frozenset({"copay_rate", "copay_basis", "pharmacy_rate_tertiary_hospital",
                            "pharmacy_rate_general_hospital"})
UNDIRECTED_EVENTS = {
    "2014-177": ("별표3 띄어쓰기와 문장부호만 다르다", frozenset({
        ("V247", "중증질환|occurrence:1"), ("V248", "중증질환|occurrence:1"), ("V249", "중증질환|occurrence:1"),
        ("V250", "중증질환|occurrence:1")
    })),
    "2021-112": ("조문 인용 표기(「」)와 띄어쓰기만 다르다", frozenset({
        ("V008", "가정간호|occurrence:1"), ("V194", "가정간호|occurrence:1"), ("V231", "가정간호|occurrence:1"),
        ("V251", "가정간호|occurrence:1"), ("V274", "가정간호|occurrence:1"), ("V293", "가정간호|occurrence:1"),
        ("V301", "가정형 호스피스|occurrence:1"), ("V302", "가정형 호스피스|occurrence:1"), ("V303", "가정형 호스피스|occurrence:1"),
        ("V304", "가정형 호스피스|occurrence:1"), ("V801", "가정간호|occurrence:1"), ("V811", "가정간호|occurrence:1")
    })),
    "2021-170": ("별표3 문구 보완과 조문 조사(와→과)만 다르다", frozenset({
        ("V194", "가정간호|occurrence:1"), ("V231", "가정간호|occurrence:1"), ("V247", "중증질환|occurrence:1"),
        ("V248", "중증질환|occurrence:1"), ("V250", "중증질환|occurrence:1"), ("V251", "가정간호|occurrence:1"),
        ("V293", "가정간호|occurrence:1"), ("V301", "가정형 호스피스|occurrence:1"), ("V302", "가정형 호스피스|occurrence:1"),
        ("V303", "가정형 호스피스|occurrence:1"), ("V304", "가정형 호스피스|occurrence:1"), ("V801", "가정간호|occurrence:1"),
        ("V811", "가정간호|occurrence:1")
    })),
    "2021-362": ("조문 인용 표기(「」)와 띄어쓰기만 다르다", frozenset({
        ("V008", "가정간호|occurrence:1"), ("V194", "가정간호|occurrence:1"), ("V231", "가정간호|occurrence:1"),
        ("V251", "가정간호|occurrence:1"), ("V274", "가정간호|occurrence:1"), ("V274", "가정간호|occurrence:2"),
        ("V293", "가정간호|occurrence:1"), ("V301", "가정형 호스피스|occurrence:1"), ("V302", "가정형 호스피스|occurrence:1"),
        ("V303", "가정형 호스피스|occurrence:1"), ("V304", "가정형 호스피스|occurrence:1"), ("V801", "가정간호|occurrence:1"),
        ("V811", "가정간호|occurrence:1")
    })),
    "2021-315": ("조문 인용 표기(「」)와 띄어쓰기만 다르다", frozenset({
        ("V008", "가정간호|occurrence:1"), ("V194", "가정간호|occurrence:1"), ("V231", "가정간호|occurrence:1"),
        ("V251", "가정간호|occurrence:1"), ("V274", "가정간호|occurrence:1"), ("V274", "가정간호|occurrence:2"),
        ("V293", "가정간호|occurrence:1"), ("V801", "가정간호|occurrence:1"), ("V811", "가정간호|occurrence:1")
    })),
}


def replay_state(ledger, day):
    state = {}
    for segment in ledger.replay(day):
        identity = segment.key.identity
        if identity.level == TRANSITIONAL_LEVEL:
            continue
        state[(identity.value, identity.scope)] = {
            field.name: (key_text(field.value), field.unit) for field in segment.assignments if field.value is not None}
    return state


def event_index(data):
    issued = {edition["id"]: (edition["issued_date"], edition["effective_date"]) for edition in data["editions"]}
    found = defaultdict(list)
    for edition in data["editions"]:
        for event in edition["events"]:
            key = (event["key"]["value"], event["key"]["scope"])
            found[key].append((event.get("effective_date") or edition["effective_date"], issued[edition["id"]][0],
                               edition["id"], "effective_date" in event))
    return found


def mismatch_reason(edition, key, row, events):
    source = edition.source
    day = source.effective
    if row is not None and edition.stale is not None and row.category in STALE_ANNEXES[source.notice].categories:
        return "stale_table"
    if row is not None and row.category in edition.carried:
        return "carried"
    for effective, issued, edition_id, deferred in events.get(key, ()):
        if edition_id == source.id and deferred and effective > day:
            return "proviso"
        if edition_id != source.id and effective <= day and issued > source.issued:
            return "later_issue"
        if edition_id != source.id and effective > day and issued <= source.issued:
            return "future_content"
    return None


def check_editions(editions, data, ledger):
    events = event_index(data)
    rows = []
    for edition in editions:
        source = edition.source
        expected = {key: values(row) for key, row in edition.rows.items() if row.level != TRANSITIONAL_LEVEL}
        actual = replay_state(ledger, source.effective)
        explained = dict.fromkeys(SNAPSHOT_REASONS, 0)
        for key in sorted(expected.keys() | actual.keys()):
            if expected.get(key) == actual.get(key):
                continue
            row = edition.rows.get(key)
            if row is None:
                row = next((candidate.rows[key] for candidate in editions if key in candidate.rows), None)
            reason = mismatch_reason(edition, key, row, events)
            if reason is None:
                raise ValueError(f"판 원문과 재생값이 다릅니다 ({source.notice}: {key}).")
            explained[reason] += 1
        rows.append(dict(notice=source.notice, edition_id=source.id, issued=source.issued, effective=source.effective,
                         kind=source.kind,
                         annexes=[dict(ordinal=annex.ordinal, file_id=annex.file_id, format=annex.format,
                                       title=annex.title, rows=len(reading.rows),
                                       category=category.name if category is not None else None)
                                  for annex, reading, category in edition.annexes],
                         assignments=len(edition.rows),
                         explained_differences={name: count for name, count in explained.items() if count}))
    return rows


def check_provisos(editions, data):
    applied = defaultdict(list)
    for record in data["editions"]:
        for event in record["events"]:
            if "effective_date" in event:
                applied[record["notice"]].append((event["key"]["value"], event["key"]["scope"],
                                                  event["effective_date"]))
    reviewed = []
    for edition in editions:
        for item in edition.provisos:
            rows = sorted(entry for entry in applied[edition.source.notice] if entry[2] == item.effective)
            if item.kind == ANNEX_ROWS and not rows:
                raise ValueError(f"부칙 단서가 적용된 행이 없습니다 ({edition.source.notice}).")
            reviewed.append(dict(notice=edition.source.notice, clause=item.clause, kind=item.kind,
                                 effective=item.effective,
                                 rows=[dict(code=code, scope=scope) for code, scope, _ in rows]))
    return reviewed


def check_directives(data):
    results = []
    for edition in data["editions"][1:]:
        notice = edition["notice"]
        directive = DIRECTIVES[notice]
        reason, tolerated = UNDIRECTED_EVENTS.get(notice, ("", frozenset()))
        outside = set()
        for event in edition["events"]:
            identity = event["key"]
            if identity["level"] == TRANSITIONAL_LEVEL:
                continue
            category = identity["scope"].split("|")[0]
            fields = {item["name"] for item in event.get("patch", ())}
            if event["operation"] == "change" and fields and fields <= ARTICLE_FIELDS:
                covered = ARTICLE_OF[category] in directive.articles
            else:
                covered = category in directive.annexes
            if not covered:
                outside.add((identity["value"], identity["scope"]))
        results.append(dict(notice=notice, source=directive.kind, file_id=directive.file_id,
                            outside=len(outside), tolerated=len(tolerated), reason=reason,
                            matches=outside == set(tolerated)))
    return expect(results, "개정문 대조")


def expect(results, label):
    failed = [row for row in results if not row["matches"]]
    if failed:
        raise ValueError(f"{label} 기대값과 재생값이 다릅니다 ({failed}).")
    return results


def checkpoint_values(ledger):
    results = []
    notices = {edition.id: edition.notice for edition in ledger.editions}
    for notice, day, code, scope, field, expected in CHECKPOINTS:
        matched = [segment for segment in ledger.replay(day)
                   if (segment.key.identity.value, segment.key.identity.scope) == (code, scope)]
        assignments = {item.name: item for item in matched[0].assignments} if matched else {}
        actual = assignments.get(field)
        source = notices[actual.evidence.edition_id] if actual is not None else None
        value = actual.value if actual is not None else None
        present = bool(matched)
        results.append(dict(notice=notice, day=day, code=code, scope=scope, field=field, expected=expected,
                            actual=value, actual_notice=source,
                            matches=present and value == expected and (expected is None or source == notice)))
    return expect(results, "검증점")


def presence_checks(ledger):
    results = []
    for day, code, scope, expected in PRESENCE_CHECKS:
        state = exception_on(ledger, day, code=code)
        present = any(row["scope"] == scope for row in state["rows"])
        results.append(dict(day=day, code=code, scope=scope, expected=expected, actual=present,
                            state=state["state"], matches=present == expected))
    return expect(results, "등재 여부")


def boundary_states(ledger):
    results = []
    for day, expected in ((ledger.covered_from, True), ("20090630", False), ("20261208", True),
                          (ledger.covered_until, False)):
        state = exception_on(ledger, day, code="V193")
        results.append(dict(day=day, state=state["state"], rows=len(state["rows"]),
                            matches=(state["rows"] != []) == expected
                            and (expected or state["state"] == UNKNOWN_STATE)))
    return expect(results, "적용 구간")


def build_checked_ledger(root, sources=SOURCES):
    editions = read_editions(root, sources)
    data = assemble(editions)
    ledger = ledger_from_json(**data)
    report = dict(editions=check_editions(editions, data, ledger), provisos=check_provisos(editions, data),
                  checkpoints=checkpoint_values(ledger), presence=presence_checks(ledger),
                  boundaries=boundary_states(ledger), directives=check_directives(data),
                  covered_from=ledger.covered_from,
                  covered_until=ledger.covered_until,
                  events=sum(len(edition["events"]) for edition in data["editions"]),
                  unknown_state=UNKNOWN_STATE, not_listed_state=NOT_LISTED)
    return data, report
