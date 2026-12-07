from collections import Counter

from drug_criteria.contracts.ledger import ledger_from_json
from drug_criteria.l1.selective_benefit import (
    INCOMPLETE_ROWS, LIST_STATES, NOT_LISTED, REMARKS, REVIEWED_CHECKS, SOURCES, TOLERATED_FIELDS, UNKNOWN_STATE,
    assemble, check_exceptions, derive, key_text, read_editions, remark_references, selective_benefit_on, text_check, values,
)


CHECKPOINTS = (
    ("자658", "20180901", "선별급여", (("경피적 대동맥판삽입", ("80",), "2018-168"),), ()),
    ("다339다", "20190101", "선별급여", (("양전자방출단층촬영-뇌-(3)F-18 FP-CIT", ("50",), "2018-283"), ("양전자방출단층촬영-뇌-(4)C-11 메치오닌", ("80",), "2018-283"),), ()),
    ("누132마(1)", "20190630", NOT_LISTED, (), ()),
    ("누132마(1)", "20190701", "선별급여", (("혈소판약물반응검사[간이검사]-아스피린", ("50",), "2019-76"),), ()),
    ("250031", "20210531", UNKNOWN_STATE, (), ()),
    ("250009", "20210601", "급여중지", (("관상동맥내 압력(혈류예비력) 측정용", (), "2021-157"),), ()),
    ("누763가", "20220430", "선별급여", (("NK세포 활성도 검사-[정밀면역검사]", ("80",), "2021-157"),), ()),
    ("누763가", "20220501", "선별급여", (("NK세포 활성도 검사-[정밀면역검사]", ("90",), "2022-88"),), ()),
    ("자658가", "20220430", "선별급여", (("경피적대동맥판 삽입", ("80",), "2021-157"),), ()),
    ("자658가", "20220501", NOT_LISTED, (), (("2022-88", "급여 전환"),)),
    ("250283", "20220630", NOT_LISTED, (), ()),
    ("250283", "20220701", "선별급여", (("고주파를 이용한 편도·아데노이드 절제술용 전극", ("80",), "2022-127"),), ()),
    ("250279", "20220401", "선별급여", (("수술후 유착방지용", ("80",), "2022-140"),), ()),
    ("250304", "20240401", "선별급여", (("피부봉합용 액상접착제", ("90",), "2024-66"),), ()),
    ("노489", "20241201", "비급여 전환", (("NK세포 활성도 검사-[정밀면역검사]", (), "2024-216"),), ()),
    ("자658주", "20250201", "선별급여", (("경피적 대동맥판삽입-필터형 뇌색전방어기구를 이용한 경우", ("80",), "2025-8"),), ()),
    ("자658", "20250201", NOT_LISTED, (), ()),
    ("다339다", "20250701", "선별급여", (("양전자방출 단층촬영_F-18 FP-CIT", ("50",), "2021-157"), ("양전자방출 단층촬영_Ga-68 에도트레오타이드(도타톡)", ("80",), "2022-237"),), (("2025-105", "필수급여 전환"),)),
    ("자658-2", "20260301", "선별급여", (("경피적 승모판막 재치환술 [심방중격 접근]", ("80",), "2026-35"),), ()),
    ("관리1가", "20260630", NOT_LISTED, (), ()),
    ("관리1가", "20260701", "선별급여", (("도수치료", ("95",), "2026-135"),), ()),
    ("나633-1", "20260731", "선별급여", (("비디오 두부충동검사", ("80",), "2021-137"),), ()),
    ("나633-1", "20260801", "선별급여", (("비디오 두부충동검사", ("50",), "2026-165"),), ()),
    ("250306", "20260731", NOT_LISTED, (), ()),
    ("250306", "20260815", "선별급여", (("복강경 탈장 수술 메쉬 고정용 접착제", ("90",), "2026-165"),), ()),
    ("누763가", "20241031", "선별급여", (("NK세포 활성도 검사-[정밀면역검사]", ("90",), "2022-88"),), ()),
    ("누763가", "20241101", NOT_LISTED, (), (("2024-216", "비급여 전환"),)),
    ("250134", "20241101", NOT_LISTED, (), (("2024-216", "필수급여 전환"),)),
    ("250228", "20241101", "선별급여", (("카테터 고정용", ("50",), "2024-216"),), ()),
    ("노372", "20241101", "비급여 전환", (("약물 및 독물-에탄올 [화학반응 -장비측정](정량) -간이검사", (), "2024-216"),), ()),
    ("다417가", "20260228", "선별급여", (("수술 중 방사선치료", ("80",), "2023-173"),), ()),
    ("다417가", "20260301", "선별급여", (("수술 중 방사선치료", ("90",), "2026-44"),), ()),
    ("누743가", "20260301", NOT_LISTED, (), (("2026-44", "비급여 전환"),)),
    ("누100거", "20260301", NOT_LISTED, (), (("2026-44", "비급여 전환"),)),
    ("누400나", "20240501", NOT_LISTED, (), (("2024-69", "비급여 전환"),)),
    ("누000라", "20241001", NOT_LISTED, (), (("2024-197", "비급여 전환"),)),
    ("자661-1", "20260401", NOT_LISTED, (), (("2026-73", "비급여 전환"),)),
    ("250185", "20260401", NOT_LISTED, (), (("2026-73", "비급여 전환"),)),
    ("250500", "20260301", "선별급여", (("경피적 승모판막 재치환술 [심방중격 접근]", ("80",), "2026-52"),), ()),
    ("나759", "20210601", NOT_LISTED, (), ()),
    ("나759주2", "20210601", "선별급여", (("기관지경검사- 전자기유도기법을 시행할 경우", ("50",), "2021-157"),), ()),
    ("나610-3", "20240501", "선별급여", (("신경학적 동공지수 검사[1일당]", ("50",), "2024-50"),), ()),
    ("자453-2", "20181115", "선별급여", (("천미골 기형종 태아에서의 고주파 융해술", ("50",), "2018-226"),), ()),
    ("자760", "20190515", "선별급여", (("위식도역류질환의 내시경적 고주파치료술", ("80",), "2019-79"),), ()),
    ("나683-1", "20190515", "선별급여", (("전기저항기법에 기반한 눈물의 삼투압 측정 [편측]", ("80",), "2019-79"),), ()),
    ("자664-1", "20190515", "선별급여", (("전립선동맥색전술", ("80",), "2019-79"),), ()),
    ("자200-3", "20190515", "선별급여", (("클립을 이용한 좌심방이 폐쇄술", ("50",), "2019-79"),), ()),
    ("250281", "20260831", "선별급여", (("고주파를 이용한 하비갑개 용적감소술용 전극", ("80",), "2022-127"),), ()),
    ("250281", "20260901", "선별급여", (("하비갑개 용적감소술용 PROBE", ("80",), "2026-179"),), ()),
    ("누490라", "20260901", "선별급여", (("비타민-[정밀면역검사-간이검사]", ("90",), "2021-157"),), ()),
    ("누661나", "20201201", NOT_LISTED, (), ()),
    ("자504차", "20200201", NOT_LISTED, (), ()),
    ("누421-1가", "20201031", NOT_LISTED, (), ()),
    ("누421-1가", "20201201", "선별급여", (("알파피토프로틴 동종효소-분획분석", ("80",), "2020-230"),), ()),
    ("250040", "20220115", UNKNOWN_STATE, (), ()),
    ("250040", "20220201", "급여중지", (("중재적 시술시 사용되는 혈전제거용", (), "2022-20"),), ()),
    ("250010", "20220228", "선별급여 · 해당일 확인 불가", (("1회용 초음파/전파절삭기(복강경 등 내시경하 수술용-일체형)", ("80",), "2021-157"), ("중재적 시술시 사용되는 혈전제거용", (), "2022-44"),), ()),
    ("250010", "20220301", "선별급여", (("1회용 초음파/전파절삭기(복강경 등 내시경하 수술용-일체형)", ("80",), "2021-157"), ("중재적 시술시 사용되는 혈전제거용", ("80",), "2022-44"),), ()),
    ("250010", "20250701", "선별급여", (("1회용 초음파/전파절삭기(복강경 등 내시경하 수술용-일체형)", ("80",), "2021-157"),), ()),
)
FIELD_CHECKS = (
    ("누589마", "20221031", "applied_from", ("20171201",)),
    ("누589마", "20221101", "applied_from", ("20221101",)),
    ("누589마", "20231201", "applied_from", ("20221101",)),
    ("250242", "20210901", "note", ("기준",)),
    ("250243", "20210901", "note", ("기준",)),
    ("250244", "20210901", "note", ("기준",)),
    ("250245", "20210901", "note", ("기준",)),
    ("250125", "20210601", "applied_from", ("20190801",)),
    ("250125", "20220131", "remarks", (1,)),
    ("250125", "20220201", "applied_from", ("20190101",)),
    ("250125", "20220201", "remarks", (0,)),
    ("250300", "20240201", "applied_from", ("20240201",)),
    ("250300", "20240201", "note", ("기준",)),
    ("누661", "20210301", "applied_from", ("20190701",)),
    ("누661", "20210228", "applied_from", ("20201201",)),
    ("250171", "20230801", "applied_from", ("20230401",)),
    ("250254", "20230801", "applied_from", ("20230401",)),
    ("250171", "20250101", "applied_from", ("20250101",)),
    ("250251", "20260801", "code_name", ("봉합용 고정재료- 봉합기(일반형)",)),
    ("250251", "20261208", "code_name", ("봉합용 고정재료- 봉합기(일반형)",)),
    ("나725다(2)다)", "20220201", "item", ("심전도 검사-심전도 감시-홀터기록",)),
    ("나725다(2)다)", "20220201", "copay_rates", (["80"],)),
    ("나725다(2)다)", "20220201", "applied_from", ("20220201",)),
    ("나725다(2)다)", "20220201", "evaluation_cycle", ("3년",)),
    ("나725다(2)다)", "20220201", "note", ("기준",)),
    ("나725다(2)다)", "20260801", "applied_from", ("20260801",)),
    ("나725다(2)다)", "20260801", "evaluation_round", ("1",)),
    ("250289", "20251231", "evaluation_round", (None,)),
    ("250289", "20260101", "evaluation_round", ("1",)),
    ("누749", "20261130", "note", (None,)),
    ("누749", "20261201", "note", ("기준",)),
    ("자428-2", "20260201", "item", ("자궁목 페서리 삽입술",)),
    ("자428-2", "20260201", "evaluation_cycle", ("추후 결정",)),
    ("250650", "20250201", "item", ("경피적 대동맥판삽입-필터형 뇌색전방어기구를 이용한 경우",)),
    ("250650", "20250430", "item", ("경피적 대동맥판삽입-필터형 뇌색전방어기구를 이용한 경우",)),
    ("250651", "20250201", "item", ("경피적 대동맥판삽입-필터형 뇌색전방어기구를 이용한 경우",)),
    ("250651", "20250430", "item", ("경피적 대동맥판삽입-필터형 뇌색전방어기구를 이용한 경우",)),
    ("누323나", "20230101", "note", (None,)),
    ("누323나", "20230118", "note", (None,)),
    ("누323나", "20230119", "note", ("기준",)),
    ("누323나", "20230201", "note", ("기준",)),
    ("250010", "20220228", "remarks", (0, 1)),
    ("250010", "20220301", "remarks", (0, 1)),
    ("250010", "20250701", "remarks", (0,)),
)
ITEM_FIELD_CHECKS = tuple(
    (item, day, "evaluation_cycle", expected)
    for item in ("IVINLINEFILTER(5㎛)", "고압용필터", "분리형니들필터", "일체형니들필터/기타형필터")
    for day, expected in (("20200630", None), ("20200701", None), ("20210531", None))
)
ITEM_CHECKS = (
    ("2020-130", "material_item", "관상동맥내압력(혈류예비력)측정용", "20201231", "active"),
    ("2020-130", "material_item", "관상동맥내압력(혈류예비력)측정용", "20210101", "ended"),
    ("2020-230", "material_item", "비침습적심박출량감시용CUFF", "20201031", None),
    ("2020-230", "material_item", "비침습적심박출량감시용CUFF", "20201101", "ended"),
    ("2021-93", "material_item", "체강순환용가온관류세트", "20210430", None),
    ("2021-93", "material_item", "체강순환용가온관류세트", "20210501", None),
)


def segment_values(segment):
    return {field.name: (field.value, field.unit) for field in segment.assignments if field.value is not None}


def snapshot_state(ledger, day):
    return {tuple(sorted(vars(segment.key.identity).items())): segment_values(segment)
            for segment in ledger.replay(day)}


def tolerant(state):
    return {name: value for name, value in state.items() if name not in TOLERATED_FIELDS}


def unexpected_keys(snapshot, now, later, withdrawn, tally, label, final=None, same_day=frozenset()):
    found = []
    for key in set(snapshot) | set(now):
        expected = values(snapshot.get(key))
        actual = now.get(key)
        if expected == actual:
            continue
        if key in withdrawn and expected is not None and actual is None:
            tally.add((label, "withdrawn_row_listed", key_text(key)))
            continue
        future = later.get(key)
        if expected == future:
            tally.add((label, "scheduled", key_text(key)))
            continue
        if actual is None and expected is not None and future is not None and values(
                snapshot[key], TOLERATED_FIELDS) == tolerant(future):
            tally.add((label, "scheduled_field_differs", key_text(key)))
            continue
        if final is not None and key in same_day and values(final.get(key)) == actual:
            tally.add((label, "same_day_reverted", key_text(key)))
            continue
        found.append(key)
    return found


def cross_checked(found, source, tally, label):
    kept = []
    for key in found:
        if source.own is not None or key_text(key) in source.stale:
            tally.add((label, "annex_cross_check", key_text(key)))
        else:
            kept.append(key)
    return kept


def withdrawn_keys(editions):
    found = {}
    for edition in editions:
        for rule in (edition.source.proviso.rows if edition.source.proviso else ()):
            if rule.operation == "withdraw":
                for key in edition.rows:
                    if (dict(key)["level"], dict(key)["value"]) == (rule.level, rule.value):
                        found[key] = rule.date
    return found


def check_editions(editions, tally):
    rows = []
    withdrawn = withdrawn_keys(editions)
    finals = {edition.source.effective: edition for edition in editions if edition.tables}
    for index, edition in enumerate(editions):
        source = edition.source
        ledger = ledger_from_json(**assemble(editions[:index + 1], None))
        events = Counter(event["operation"] for event in ledger_events(ledger, source.id))
        if not edition.tables:
            rows.append(dict(notice=source.notice, edition_id=source.id, issued=source.issued,
                             effective=source.effective, listed_effective=source.listed_effective, rows=0,
                             list_attachments=[], notice_attachment=notice_ordinal(source),
                             events=dict(sorted(events.items()))))
            continue
        last_day = str(int(ledger.covered_until) - 1)
        now = snapshot_state(ledger, source.effective)
        later = snapshot_state(ledger, last_day) if last_day >= source.effective else now
        active = {key: date for key, date in withdrawn.items() if date <= source.effective}
        final = finals.get(source.effective, edition)
        same_day = {tuple(sorted(vars(event.key).items())) for earlier in ledger.editions[:-1]
                    for event in earlier.events if (event.effective_date or earlier.effective_date) == source.effective}
        found = cross_checked(unexpected_keys(edition.rows, now, later, active, tally, source.notice,
                                              None if final is edition else final.rows, same_day),
                              source, tally, source.notice)
        if found:
            raise ValueError(f"판 원문과 재생값이 다릅니다 ({source.notice}: {dict(found[0])['value']}).")
        rows.append(dict(notice=source.notice, edition_id=source.id, issued=source.issued, effective=source.effective,
                         listed_effective=source.listed_effective, rows=len(edition.rows),
                         list_attachments=[attachment.ordinal for attachment in source.attachments
                                           if attachment.role.startswith("list")],
                         notice_attachment=notice_ordinal(source),
                         events=dict(sorted(events.items()))))
    return rows


def notice_ordinal(source):
    return next(attachment.ordinal for attachment in source.attachments if attachment.role == "notice")


def ledger_events(ledger, edition_id):
    edition = next(item for item in ledger.editions if item.id == edition_id)
    return [dict(operation=event.operation) for event in edition.events]


def deferred_row(row, actual, day):
    return row is not None and actual is None and "applied_from" in row and row["applied_from"][0] > day


def check_dates(editions, ledger, tally):
    finals = {}
    for edition in editions:
        if edition.tables:
            finals[edition.source.effective] = edition
    withdrawn = withdrawn_keys(editions)
    days = sorted(finals)
    issued = {edition.id: edition.issued_date for edition in ledger.editions}
    states = {day: snapshot_state(ledger, day) for day in days}
    results = []
    for position, day in enumerate(days):
        edition = finals[day]
        later = {}
        for other in reversed(days[position + 1:]):
            later.update(states[other])
        active = {key: date for key, date in withdrawn.items() if date <= day}
        label = f"{edition.source.notice}@{day}"
        candidates = cross_checked(unexpected_keys(edition.rows, states[day], later, active, tally, label),
                                   edition.source, tally, label)
        found = []
        for key in candidates:
            if deferred_row(edition.rows.get(key), states[day].get(key), day):
                tally.add((label, "deferred_row", key_text(key)))
            elif any(values(edition.rows.get(key)) == states[other].get(key) for other in days[position + 1:]):
                tally.add((label, "later_state", key_text(key)))
            else:
                found.append(key)
        origins = {tuple(sorted(vars(segment.key.identity).items())): segment.evidence.edition_id
                   for segment in ledger.replay(day)}
        later = sorted(key for key in found if issued.get(origins.get(key), "") > edition.source.issued)
        tally.update((label, "later_issued", key_text(key)) for key in later)
        found = [key for key in found if key not in later]
        if found:
            raise ValueError(f"시행일 기준 최종 판과 재생값이 다릅니다 ({day} {edition.source.notice}: "
                             f"{dict(found[0])['value']}).")
        results.append(dict(day=day, notice=edition.source.notice, rows=len(edition.rows),
                            later_issued=[dict(key)["value"] for key in later], matches=True))
    return results


def expect(results, label):
    failed = [row for row in results if not row["matches"]]
    if failed:
        raise ValueError(f"{label} 기대값과 재생값이 다릅니다 ({failed}).")
    return results


def checkpoint_values(ledger):
    results = []
    for code, day, state, rows, delisted in CHECKPOINTS:
        actual = selective_benefit_on(ledger, day, code)
        found_rows = tuple(sorted((row["item"], tuple(row["copay_rates"]), row["rate_notice"] or row["notice"])
                                  for row in actual["rows"]))
        found_delisted = tuple(sorted((row["notice"], row["disposition"]) for row in actual["ended"]
                                      if row["disposition"]))
        results.append(dict(code=code, day=day, expected_state=state, state=actual["state"],
                            rows=[list(row) for row in found_rows], delisted=[list(row) for row in found_delisted],
                            matches=(actual["state"], found_rows, found_delisted) == (state, tuple(sorted(rows)),
                                                                                       tuple(sorted(delisted)))))
    return expect(results, "검증점")


def field_values(ledger):
    results = []
    for code, day, name, expected in FIELD_CHECKS:
        rows = selective_benefit_on(ledger, day, code)["rows"]
        found = tuple(len(row[name]) if name == "remarks" else row[name] for row in rows)
        results.append(dict(code=code, day=day, field=name, expected=list(expected), found=list(found),
                            matches=found == expected))
    return expect(results, "필드 검증점")


def item_fields(ledger):
    results = []
    for item, day, name, expected in ITEM_FIELD_CHECKS:
        found = [next((field.value for field in segment.assignments if field.name == name), None)
                 for segment in ledger.replay(day)
                 if (segment.key.identity.level, segment.key.identity.value) == ("material_item", item)]
        results.append(dict(item=item, day=day, field=name, expected=expected, found=found,
                            matches=found == ([expected] if day >= "20200701" else [])))
    return expect(results, "품목 필드 검증점")


def item_states(ledger):
    results = []
    for notice, level, value, day, expected in ITEM_CHECKS:
        statuses = [segment.status for segment in ledger.replay(day, include_ended=True)
                    if (segment.key.identity.level, segment.key.identity.value) == (level, value)]
        results.append(dict(notice=notice, level=level, value=value, day=day, status=statuses,
                            matches=statuses == ([expected] if expected else [])))
    return expect(results, "품목명 검증점")


def boundary_states(ledger):
    results = []
    for code, day, expected in (("자658", "20180831", UNKNOWN_STATE), ("자658", ledger.covered_from, "선별급여"),
                                ("자658주", "20261208", "선별급여"), ("자658주", ledger.covered_until, UNKNOWN_STATE),
                                ("250283", "20210531", UNKNOWN_STATE), ("250009", "20210601", "급여중지")):
        state = selective_benefit_on(ledger, day, code)["state"]
        results.append(dict(code=code, day=day, state=state, matches=state == expected))
    return expect(results, "적용 구간")


def reviewed_provisos(editions):
    return [dict(notice=edition.source.notice, clause=edition.source.proviso.clause,
                 rows=[dict(level=rule.level, value=rule.value, date=rule.date, operation=rule.operation)
                       for rule in edition.source.proviso.rows])
            for edition in editions if edition.source.proviso is not None]


def incomplete_rows(ledger, reviewed=INCOMPLETE_ROWS):
    notices = {edition.id: edition.notice for edition in ledger.editions}
    first, days = {}, {ledger.covered_from}
    for edition in ledger.editions:
        days.add(edition.effective_date)
        for event in edition.events:
            first.setdefault(event.key, edition.notice)
            days.add(event.effective_date or edition.effective_date)
    found = {}
    for day in sorted(day for day in days if ledger.covered_from <= day < ledger.covered_until):
        for segment in ledger.replay(day):
            fields = {field.name: field.value for field in segment.assignments if field.value}
            identity_value = segment.key.identity
            missing = [] if fields.get("item") else ["item_missing"]
            if LIST_STATES[identity_value.scope.partition("|")[0]] == "선별급여" and not (
                    fields.get("copay_rate") or fields.get("copay_rates") or fields.get("copay_note")):
                missing.append("rate_missing")
            for kind in missing:
                pin = (first[identity_value], kind, f"{identity_value.scope}#{identity_value.value}")
                found.setdefault(pin, set()).add((segment.key.valid_from, segment.key.valid_to))
    present = set(notices.values())
    expected = {pin for pin in reviewed if pin[0] in present}
    blank = sorted(pin for pin in expected if not reviewed[pin].strip())
    if set(found) != expected or blank:
        raise ValueError(f"항목명이나 본인부담률이 빈 등재 행이 검토 목록과 다릅니다 "
                         f"(검토 없음: {sorted(set(found) - expected)}, 남은 검토: {sorted(expected - set(found))}, "
                         f"사유 없음: {blank}).")
    return [dict(notice=notice, kind=kind, key=key, reason=reviewed[(notice, kind, key)],
                 segments=[list(item) for item in sorted(found[(notice, kind, key)])])
            for notice, kind, key in sorted(found)]


def build_checked_ledger(root, sources=SOURCES):
    editions = read_editions(root, sources)
    data = assemble(editions)
    texts = text_check(editions, data["editions"])
    remarks = [remark_references(editions, remark) for remark in REMARKS]
    ledger = ledger_from_json(**data)
    tally = set()
    report = dict(editions=check_editions(editions, tally), text_differences=texts, remarks=remarks,
                  dates=check_dates(editions, ledger, tally), provisos=reviewed_provisos(editions), checkpoints=checkpoint_values(ledger),
                  fields=field_values(ledger), incomplete_rows=incomplete_rows(ledger),
                  items=item_states(ledger), item_fields=item_fields(ledger), boundaries=boundary_states(ledger),
                  covered_from=ledger.covered_from, covered_until=ledger.covered_until,
                  events=sum(len(edition["events"]) for edition in data["editions"]),
                  unknown_state=UNKNOWN_STATE, not_listed_state=NOT_LISTED)
    check_exceptions(tally, REVIEWED_CHECKS, {edition.source.notice for edition in editions}
                     | {f"{edition.source.notice}@{edition.source.effective}" for edition in editions}, "검증 예외")
    report["ledger_exceptions"] = [dict(notice=notice, kind=kind, key=key)
                                   for notice, kind, key in sorted(derive(editions)[1])]
    report["check_exceptions"] = [dict(scope=scope, kind=kind, key=key) for scope, kind, key in sorted(tally)]
    return data, report
