from collections import Counter
from dataclasses import dataclass, replace
from datetime import date, timedelta
from hashlib import sha256
import json
import re

from drug_criteria.l1.selective_benefit_sources import (
    EXCLUDED, INCOMPLETE_ROWS, LIST_ROLES, MISSING_NOTICES, REMARKS, REVIEWED_CHECKS, REVIEWED_EXCEPTIONS, SOURCES,
    TEXT_DIFFERENCES, UNSOURCED_LISTINGS, VERIFIED_THROUGH,
)
from drug_criteria.parsing.selective_benefit import (
    PARSER_VERSION, TRAILING_NOTE, amendment_tables, annex_lists, code_level, compact, date_value, document_lines, normalized_code,
    notice_date, plain, rates, stated_tables, supplement, supplement_labels,
)


FEED_ID = "mohw:admrul:43592"
REGIME = "knhi"
SCHEME = "selective_benefit"
UNIT = "percent"
UNKNOWN_STATE = "해당일 확인 불가"
NOT_LISTED = "선별급여 목록에 없음"
CODE_LEVEL_FROM = {"procedure": "20180901", "material_class": "20210601"}
LIST_STATES = {
    "annex2:selective": "선별급여", "annex2-2:selective": "선별급여",
    "annex2:suspended": "급여중지", "annex2:non_benefit": "비급여 전환",
}
LIST_LABELS = {
    "annex2:selective": "별표 2 제1호 선별급여", "annex2-2:selective": "별표 2의2 선별급여",
    "annex2:suspended": "별표 2 제2호 급여중지", "annex2:non_benefit": "별표 2 제3호 비급여 전환",
}
DATE_FIELDS = ("applied_from", "suspended_from", "non_benefit_from", "first_designated")
TEXT_FIELDS = ("code_name", "chapter", "section", "evaluation_cycle", "evaluation_round", "note", "prior_points",
               "prior_price", "prior_points_or_price")
TOLERATED_FIELDS = frozenset({"evaluation_cycle"})
STATED_FIELDS = ("applied_from", "suspended_from", "non_benefit_from")
QUOTES = "‘’“”'\""
QUOTED = re.compile(rf"[{QUOTES}]([^{QUOTES}]{{2,}}?)[{QUOTES}]")
QUOTE_RUN = re.compile(rf"[{QUOTES}][^{QUOTES}]{{2,}}?[{QUOTES}](?:(?:,|및|과|와)*[{QUOTES}][^{QUOTES}]{{2,}}?[{QUOTES}])*")
POSITION_ONLY = re.compile(r"(?:란|항목)?(?:의)?(?:다음에|하단에|상단에|앞에)")
NOT_ITEM = re.compile(r"\d{4}-\d{1,2}-\d{1,2}|.*주\d+\)|\d+%|\d+년|평가주기|적용일|비고|본인부담률|최초시행일|평가완료차수"
                      r"|분류명|분류번호|중분류코드|중분류명|항목")
ANNEX_MARK = re.compile(r"[\[［]별표(\d)(?:의\d+)?[\]］]|별표(\d)(?:의\d+)?(?=제|\d|\.)")
COLUMN_TARGET = re.compile(r"목(?:의|중)[‘’\"']?(.+?)[‘’\"']?(?:항목|란)?의(?:적용일|평가주기|평가완료차수|본인부담률|비고|항목|분류명|최초시행일)")
WHOLE_ANNEX = re.compile(r"\[?별표2(?:의\d+)?\]?(?:을|를)다음과같이(?:신설|개정)?한다$")
INSTRUCTION = re.compile(r"(?:신설|변경|삭제|정정|다음과같이|로)(?:하고|하며|한다)$")
HEADING = re.compile(r"[\[［]?별표2(?:의\d+)?[\]］]?\.?(?:제\d호(?:[가-힣]목)?(?:의|에|중)?|(?:\d\.)?(?:선별급여|급여중지|비급여전환)?(?:[가-다]\.)?"
                     r"(?:행위및치료재료|행위|치료재료)?(?:에|중|의)?)?")
CLAUSE_SPLIT = re.compile(r"하고|하며|,")
CLAUSE_TAIL = re.compile(r"(?:란|항목)?(?:을|를)?(?:각각)?(?:다음과같이)?(?:신설|변경|삭제|정정)?(?:하고|하며|한다)?$")
ANCHOR = re.compile(r".*(?:다음에|하단에|상단에|앞에)")
COLUMN_TAIL = re.compile(r"(?:의)?(?:적용일|평가주기|평가완료차수|본인부담률|비고|분류번호|분류명|중분류코드|중분류명)란?$")
STRUCTURE = re.compile(r"[가-하]\.|\d\.|.*각목$|(?:적용일|평가주기|평가완료차수|본인부담률|비고)")
PAGE_LINE = re.compile(r"\s*-\s*\d+\s*-\s*")
FOLD = str.maketrans({"․": "·", "ㆍ": "·", "‧": "·", "［": "[", "］": "]", "〔": "[", "〕": "]", "（": "(", "）": ")"})
FOLD_DROP = re.compile(rf"[-–‐‑‒_\s{QUOTES}]")


@dataclass(frozen=True)
class Edition:
    source: object
    rows: dict
    tables: dict
    supplement: dict
    removals: dict
    own_rows: dict | None = None
    own_deletes: dict | None = None
    rewrite: object = None
    carried: dict | None = None
    chain: tuple = ()
    amendment: tuple = ()
    stated: dict | None = None
    unread_tables: tuple = ()
    carried_corrections: tuple = ()


@dataclass
class Timeline:
    history: dict
    withdrawn: dict
    exceptions: set
    rules: dict


def locator(source, attachment, table, row, column=None):
    result = dict(edition_id=source.id, attachment=attachment.ordinal, sha256=attachment.sha256, table=table,
                  row=row)
    if column is not None:
        result["column"] = column
    return result


def identity(annex, scope, row):
    list_scope = f"{annex}:{scope}"
    return (("issuer", "mohw"), ("level", row.level), ("regime", REGIME), ("scheme", SCHEME),
            ("scope", list_scope if row.level == "material_item" else f"{list_scope}|{row.item}"),
            ("value", row.code))


def rule_of(key):
    values = dict(key)
    return values["level"], values["value"]


def row_fields(source, attachment, row):
    cells = dict(row.fields)
    code_cell = cells.get("code") or cells.get("item")
    fields = {}

    def put(name, value, cell, unit=None):
        fields[name] = (value, unit, locator(source, attachment, row.table, cell.row, cell.column))

    if code_cell is not None:
        put("item", row.item_text or plain(cells["item"].text), cells["item"])
        put("printed_code", row.printed_code, code_cell)
        put("list_group", row.group, code_cell)
    if "copay" in cells:
        found, note = rates(cells["copay"].text)
        if len(found) == 1:
            put("copay_rate", found[0], cells["copay"], UNIT)
        elif found:
            put("copay_rates", ", ".join(found), cells["copay"])
        if note is not None:
            put("copay_note", note, cells["copay"])
    for name in DATE_FIELDS:
        if name in cells and (value := date_value(cells[name].text)) is not None:
            put(name, value, cells[name])
    for name in TEXT_FIELDS:
        if name in cells and (value := plain(cells[name].text)):
            put(name, value, cells[name])
    return fields


def check_supplement(source, attachment, lines):
    found = supplement(lines, source.notice, source.label)
    effective = source.issued if found.effective in {"발령한날", "고시한날"} else found.effective
    if effective != source.effective:
        raise ValueError(f"부칙 시행일이 판 시행일과 다릅니다 ({source.notice}: {effective}).")
    reviewed = source.proviso.clause if source.proviso is not None else ""
    if found.remainder != reviewed:
        raise ValueError(f"검토되지 않은 부칙 단서가 있습니다 ({source.notice}: {found.remainder[:160]}).")
    return locator(source, attachment, "text", found.line)


def quote_line(source, attachment, lines, quote):
    text = [compact(line) for line in lines]
    joined = "".join(text)
    start = joined.find(quote)
    if start < 0 or joined.find(quote, start + 1) >= 0:
        raise ValueError(f"고시 문서에서 검토한 문구를 하나로 특정할 수 없습니다 ({source.notice}: {quote[:40]}).")
    offset = 0
    for number, line in enumerate(text, 1):
        offset += len(line)
        if offset > start:
            return locator(source, attachment, "text", number)


def reason_locators(source, attachment, lines):
    found = {}
    for delisting in source.delistings:
        if delisting.attachment == attachment.ordinal:
            at = quote_line(source, attachment, lines, delisting.quote)
            for rule in delisting.keys:
                found[rule] = (delisting, at)
    return found


def destination_locators(source, attachment, lines):
    return {rule: quote_line(source, attachment, lines, delisting.destination[1])
            for delisting in source.delistings
            if delisting.destination is not None and delisting.destination[0] == attachment.ordinal
            for rule in delisting.keys}


def carried_locators(source, attachment, lines):
    found = {}
    for item in source.carried:
        carried = supplement(lines, item.notice)
        if carried.effective != item.effective:
            raise ValueError(f"전문에 실린 누락 고시의 부칙 시행일이 다릅니다 ({source.notice}: {item.notice}).")
        at = locator(source, attachment, "text", carried.line)
        found.update({rule: (item.effective, at) for rule in item.keys})
    return found


def read_source(root, source):
    rows, tables, removals, destinations = {}, {}, {}, {}
    own_rows = own_deletes = rewrite = carried = None
    chain = ()
    supplement_at = None
    amendment = []
    stated, unread_tables = {}, ()
    for attachment in source.attachments:
        path = root / attachment.filename
        if attachment.ordinal in source.amendment:
            if attachment.role in LIST_ROLES:
                raise ValueError(f"개정문으로 지정한 첨부가 목록 별표입니다 ({source.notice}:{attachment.ordinal}).")
            amendment.append((attachment, document_lines(path, attachment.sha256)))
            found, unread = stated_tables(path, attachment.sha256)
            unread_tables += tuple(f"{attachment.ordinal}:{name}" for name in unread)
            for table in found:
                for row in table.rows:
                    rule = (row.level, f"{attachment.ordinal}:{table.table}" if row.level == "column" else row.code)
                    columns = frozenset("copay" if name == "copay" else name for name, _ in row.fields)
                    stated.setdefault(rule, []).append({**row_fields(source, attachment, row),
                                                        "columns": (columns, None, None)})
        if attachment.role in LIST_ROLES:
            annex = LIST_ROLES[attachment.role]
            for table in annex_lists(path, attachment.sha256, attachment.layout):
                tables.setdefault(f"{annex}:{table.scope}", (attachment, table.table))
                for row in table.rows:
                    key = identity(annex, table.scope, row)
                    if key in rows:
                        raise ValueError(f"같은 판에 같은 항목 행이 둘 이상입니다 ({source.notice}:{row.table}:{row.row}).")
                    rows[key] = row_fields(source, attachment, row)
        elif attachment.role == "notice":
            lines = document_lines(path, attachment.sha256)
            supplement_at = check_supplement(source, attachment, lines)
            if (notice_date(lines, source.notice) or notice_date(lines, source.label or "")) != source.issued:
                raise ValueError(f"고시 문서의 발령일이 판 발령일과 다릅니다 ({source.notice}).")
            carried = carried_locators(source, attachment, lines)
            chain = supplement_labels(lines)
            removals.update(reason_locators(source, attachment, lines))
            destinations.update(destination_locators(source, attachment, lines))
            if source.rewrite is not None and source.rewrite[0] == attachment.ordinal:
                rewrite = quote_line(source, attachment, lines, source.rewrite[1])
        elif attachment.role in {"reason", "text"}:
            lines = document_lines(path, attachment.sha256)
            removals.update(reason_locators(source, attachment, lines))
            destinations.update(destination_locators(source, attachment, lines))
            if source.rewrite is not None and source.rewrite[0] == attachment.ordinal:
                rewrite = quote_line(source, attachment, lines, source.rewrite[1])
        else:
            raise ValueError(f"알 수 없는 첨부 역할입니다 ({source.notice}:{attachment.ordinal}).")
        if source.own is not None and source.own.attachment == attachment.ordinal:
            own_rows, own_deletes = read_amendment(source, attachment, path)
    if supplement_at is None:
        raise ValueError(f"부칙을 확인할 첨부가 없습니다 ({source.notice}).")
    if len(amendment) != len(source.amendment):
        raise ValueError(f"검토한 개정문 첨부가 없습니다 ({source.notice}).")
    if source.own is not None and own_rows is None:
        raise ValueError(f"검토한 개정문 첨부가 없습니다 ({source.notice}).")
    if source.rewrite is not None and rewrite is None:
        raise ValueError(f"전부개정 문구를 확인할 첨부가 없습니다 ({source.notice}).")
    if not tables and source.own is None:
        raise ValueError(f"선별급여 목록 별표가 없습니다 ({source.notice}).")
    if len(rows) != source.rows:
        raise ValueError(f"목록 행 수가 검토한 값과 다릅니다 ({source.notice}: {len(rows)}건, 검토 {source.rows}건).")
    if sum(len(item.keys) for item in source.delistings) != len(removals):
        raise ValueError(f"검토한 삭제 사유를 모두 확인하지 못했습니다 ({source.notice}).")
    if set(destinations) != {rule for item in source.delistings if item.destination is not None for rule in item.keys}:
        raise ValueError(f"검토한 삭제 행의 이동 문구를 모두 확인하지 못했습니다 ({source.notice}).")
    removals = {rule: (delisting, at, destinations.get(rule, at)) for rule, (delisting, at) in removals.items()}
    rules = {(rule.level, rule.value): rule for rule in (source.proviso.rows if source.proviso else ())}
    for rule in rules.values():
        matched = [fields for key, fields in rows.items() if rule_of(key) == (rule.level, rule.value)]
        if not matched:
            raise ValueError(f"부칙 단서의 대상 행이 목록에 없습니다 ({source.notice}: {rule.value}).")
        for fields in matched:
            applied = fields.get("applied_from")
            if rule.operation == "apply" and (applied is None or applied[0] != rule.date):
                raise ValueError(f"부칙 단서 시행일과 목록 적용일이 다릅니다 ({source.notice}: {rule.value}).")
    deferred = Counter(fields["applied_from"][0] for key, fields in rows.items()
                       if rule_of(key) not in rules and rule_of(key) not in carried and "applied_from" in fields
                       and fields["applied_from"][0] > source.effective)
    if dict(deferred) != dict(source.deferred):
        raise ValueError(f"판 시행일 뒤의 적용일이 검토한 값과 다릅니다 ({source.notice}: {dict(sorted(deferred.items()))}).")
    for key, fields in rows.items():
        if rule_of(key) in carried and fields.get("applied_from", (None,))[0] != carried[rule_of(key)][0]:
            raise ValueError(f"누락 고시 행의 적용일이 부칙 시행일과 다릅니다 ({source.notice}: {rule_of(key)[1]}).")
    return Edition(source, rows, tables, supplement_at, removals, own_rows, own_deletes, rewrite, carried, chain,
                   tuple(amendment), stated, unread_tables)


def read_amendment(source, attachment, path):
    specs = source.own.tables
    found = amendment_tables(path, attachment.sha256, [(item.index, item.scope, item.group) for item in specs])
    rows = {}
    for spec, table in zip(specs, found):
        for row in table.rows:
            key = identity("annex2", table.scope, row)
            if key in rows:
                raise ValueError(f"개정문에 같은 항목 행이 둘 이상입니다 ({source.notice}:{row.table}:{row.row}).")
            fields = row_fields(source, attachment, row)
            rows[key] = (fields, spec.replaces_item)
    lines = document_lines(path, attachment.sha256)
    text = [compact(line) for line in lines]
    joined = "".join(text)
    deletes = {}
    for item in source.own.deletions:
        start = joined.find(item.quote)
        if start < 0:
            raise ValueError(f"개정문에서 삭제 지시를 찾을 수 없습니다 ({source.notice}: {item.value}).")
        offset = 0
        for number, line in enumerate(text, 1):
            offset += len(line)
            if offset > start:
                deletes[(item.level, item.value)] = locator(source, attachment, "text", number)
                break
    return rows, deletes


def own_targets(edition, timeline):
    day = edition.source.effective
    targets = {key: fields for key, history in timeline.history.items()
               if (fields := state_at(history, day)) is not None}
    replaced = {(dict(key)["scope"]) for key, (_, replaces) in edition.own_rows.items() if replaces}
    for key in list(targets):
        if dict(key)["scope"] in replaced or rule_of(key) in edition.own_deletes:
            del targets[key]
    matched = {rule for rule in edition.own_deletes if any(rule_of(key) == rule for key in timeline.history)}
    if matched != set(edition.own_deletes):
        raise ValueError(f"개정문의 삭제 대상이 목록에 없습니다 ({edition.source.notice}).")
    targets.update({key: fields for key, (fields, _) in edition.own_rows.items()})
    by_text = {key_text(key): key for key in targets}
    for item in edition.source.corrections:
        if item.quote is None:
            continue
        key = by_text.get(item.key)
        if key is None or targets[key].get(item.field, (None,))[0] != item.printed:
            raise ValueError(f"개정문 값으로 고칠 행을 확인할 수 없습니다 ({edition.source.notice}: {item.key} {item.field}).")
        value = corrected_field(edition, key, item)
        fields = corrected_row(targets[key], item.field, value)
        targets[key] = {**fields, "printed_code": (*fields["printed_code"][:2], value[2])}
    return targets


def check_chain(editions, missing=MISSING_NOTICES):
    known = ({edition.source.notice for edition in editions} | {edition.source.label for edition in editions}
             | {item.notice for edition in editions for item in edition.source.carried} | set(missing))
    start = editions[0].source.issued
    absent = sorted({notice for edition in editions for notice, day in edition.chain
                     if day >= start and notice not in known})
    if absent:
        raise ValueError(f"전문의 부칙에 있으나 원장에 없는 고시가 있습니다 ({', '.join(absent)}).")
    listed = {notice for edition in editions for notice, _ in edition.chain}
    stale = sorted(notice for notice in missing if notice not in listed)
    if stale:
        raise ValueError(f"누락 고시 목록이 전문의 부칙과 맞지 않습니다 ({', '.join(stale)}).")


def read_editions(root, sources=SOURCES):
    editions = tuple(read_source(root, source) for source in sources)
    if any(item.effective >= editions[0].source.effective or item.id in {source.id for source in sources}
           for item in EXCLUDED):
        raise ValueError("제외한 판이 적용 범위 안에 있습니다.")
    check_chain(editions)
    return apply_corrections(editions)


def stated_field(edition, key, name):
    versions = (edition.stated or {}).get(rule_of(key), ())
    found = [fields[name] for fields in versions if name in fields]
    if not found and versions and all(name in fields["columns"][0] for fields in versions):
        return None, None, versions[0]["printed_code"][2]
    if len({value for value, _, _ in found}) != 1:
        raise ValueError(f"개정문에서 값을 하나로 확인할 수 없습니다 ({edition.source.notice}: {key_text(key)} {name}).")
    return found[0]


def corrected_field(edition, key, item):
    if item.quote is None:
        return stated_field(edition, key, item.field)
    for attachment, lines in edition.amendment:
        if item.quote in "".join(compact(line) for line in lines):
            return item.corrected, None, quote_line(edition.source, attachment, lines, item.quote)
    raise ValueError(f"개정문에서 검토한 정정 문구를 찾을 수 없습니다 ({edition.source.notice}: {item.key}).")


def renamed_text(text, item):
    scope, _, value = text.rpartition("#")
    return f"{scope.partition('|')[0]}|{item.replace(' ', '')}#{value}"


def corrected_text(item):
    return renamed_text(item.key, item.corrected) if item.field == "item" else item.key


def corrected_rows(rows, key, name, value):
    fields = corrected_row(rows[key], name, value)
    if name != "item":
        return {**rows, key: fields}
    scope = dict(key)["scope"].partition("|")[0]
    renamed = tuple((part, f"{scope}|{value[0].replace(' ', '')}" if part == "scope" else text) for part, text in key)
    if renamed in rows:
        raise ValueError(f"항목명을 고친 행이 이미 있는 행과 겹칩니다 ({key_text(renamed)}).")
    return {(renamed if other == key else other): (fields if other == key else cell) for other, cell in rows.items()}


def corrected_row(fields, name, value):
    if value[0] is None:
        return {field: cell for field, cell in fields.items() if field != name}
    return {**fields, name: value}


def apply_corrections(editions):
    active, corrected = {}, []
    for edition in editions:
        rows = dict(edition.rows)
        carried = []
        by_text = {key_text(key): key for key in rows}
        if edition.tables:
            for (text, name), (printed, value) in list(active.items()):
                if text in edition.source.stale:
                    continue
                key = by_text.get(text)
                if key is None or rows[key].get(name, (None,))[0] != printed:
                    del active[(text, name)]
                    continue
                cell = rows[key].get(name) or rows[key]["printed_code"]
                rows = corrected_rows(rows, key, name, (value[0], value[1], cell[2]))
                carried.append(renamed_text(text, value[0]) if name == "item" else text)
        for item in edition.source.corrections:
            if not edition.tables:
                active[(item.key, item.field)] = (item.printed, corrected_field(edition, None, item))
                continue
            key = by_text.get(item.key)
            if key is None or rows[key].get(item.field, (None,))[0] != item.printed:
                raise ValueError(f"개정문 값으로 고칠 행을 확인할 수 없습니다 ({edition.source.notice}: {item.key} {item.field}).")
            stated = corrected_field(edition, key, item)
            if stated[0] != item.corrected:
                raise ValueError(f"개정문의 값이 검토한 값과 다릅니다 ({edition.source.notice}: {item.key} {item.field}).")
            active[(item.key, item.field)] = (item.printed, stated)
            rows = corrected_rows(rows, key, item.field, stated)
        corrected.append(replace(edition, rows=rows, carried_corrections=tuple(carried)))
    return tuple(corrected)


def values(fields, tolerated=frozenset()):
    if fields is None:
        return None
    return {name: (value, unit) for name, (value, unit, _) in fields.items() if name not in tolerated}


def state_at(history, day):
    current = None
    for entry in history:
        if entry[0] <= day:
            current = entry[2]
    return current


def absence_locator(edition, key):
    if not edition.tables:
        return edition.supplement
    scope = dict(key)["scope"].split("|")[0]
    attachment, table = edition.tables.get(scope) or next(iter(edition.tables.values()))
    return locator(edition.source, attachment, table, 1)


def make_event(source, sequence, operation, key, day, evidence, fields=None, previous=None, effective=None):
    event = dict(key=dict(key), operation=operation, order=sequence, evidence=evidence)
    digest = sha256(json.dumps([event["key"], day], ensure_ascii=False, sort_keys=True).encode()).hexdigest()[:16]
    event["id"] = f"{source.id}:{operation}:{digest}"
    if effective is not None and day != source.effective:
        event["effective_date"], event["effective_evidence"] = day, effective
    if fields is not None:
        old = values(previous) or {}
        event["patch"] = [dict(name=name, value=value, unit=unit, evidence=evidence_at)
                          for name, (value, unit, evidence_at) in sorted(fields.items())
                          if old.get(name) != (value, unit)]
        event["patch"] += [dict(name=name, value=None, evidence=fields["printed_code"][2])
                           for name in sorted(set(old) - set(fields)) if old[name][0] is not None]
    return day, event, fields


def stated_date(fields):
    return next((fields[name][0] for name in STATED_FIELDS if fields and fields.get(name, (None,))[0]), None)


def key_text(key):
    values_of = dict(key)
    return f"{values_of['scope']}#{values_of['value']}"


def note(timeline, source, kind, key):
    timeline.exceptions.add((source.notice, kind, key_text(key)))


def reverted_same_day(edition, final, history, current, key):
    return (final is not None and final is not edition.rows
            and any(entry[0] == edition.source.effective for entry in history)
            and values(edition.rows.get(key)) != values(final.get(key)) and values(final.get(key)) == values(current))


def key_events(edition, sequence, timeline, key, final=None):
    source = edition.source
    history = timeline.history.get(key, [])
    target = edition.rows.get(key)
    rule = rule_of(key)
    if key_text(key) in source.stale:
        note(timeline, source, "annex_stale", key)
        return []
    if key in timeline.withdrawn and target is not None:
        note(timeline, source, "withdrawn_row_listed", key)
        return []
    proviso = {(item.level, item.value): item for item in (source.proviso.rows if source.proviso else ())}.get(rule)
    current = state_at(history, source.effective)
    if reverted_same_day(edition, final, history, current, key):
        note(timeline, source, "same_day_reverted", key)
        return []
    pending = [entry for entry in history if entry[0] > source.effective]
    if pending:
        future = history[-1][2]
        if values(target) == values(future):
            note(timeline, source, "scheduled_restated", key)
            return []
        if current is None and target is None and source.supersedes_scheduled:
            note(timeline, source, "scheduled_superseded", key)
            evidence = edition.rewrite
            if evidence is None:
                evidence = absence_locator(edition, key)
                note(timeline, source, "delete_without_text", key)
            return [make_event(source, sequence, "delete", key, pending[-1][0], evidence, effective=edition.supplement)]
        if current is None and target is None:
            note(timeline, source, "scheduled_omitted", key)
            return []
        if current is None and values(target, TOLERATED_FIELDS) == values(future, TOLERATED_FIELDS):
            note(timeline, source, "scheduled_field_differs", key)
            return []
        raise ValueError(f"예정된 변경과 판 내용이 다릅니다 ({source.notice}: {rule[1]}).")
    events = []
    day, effective = source.effective, None
    if proviso is not None and proviso.operation == "apply":
        day, effective = proviso.date, edition.supplement
    elif edition.carried and rule in edition.carried and target is not None:
        day, effective = edition.carried[rule]
    elif target is not None and "applied_from" in target and target["applied_from"][0] > source.effective:
        day, effective = target["applied_from"][0], target["applied_from"][2]
    if values(current) != values(target):
        stated = stated_date(target)
        before = max((entry[0] for entry in timeline.rules.get(rule, []) if entry[0] <= source.effective), default="")
        if stated is not None and before < stated < day and (current is None or stated != stated_date(current)):
            note(timeline, source, "applied_before_event", key)
        if current is None:
            events.append(make_event(source, sequence, "new", key, day, target["printed_code"][2], target,
                                     effective=effective))
        elif target is None:
            removal = edition.removals.get(rule)
            evidence = (edition.own_deletes or {}).get(rule) or (removal[1] if removal is not None else None)
            if evidence is None and edition.rewrite is not None:
                evidence = edition.rewrite
            renamed_to = [fields for other, fields in sorted(edition.rows.items())
                          if rule_of(other) == rule and other != key
                          and state_at(timeline.history.get(other, []), source.effective) is None]
            if evidence is None and renamed_to:
                evidence = renamed_to[0]["printed_code"][2]
            if evidence is None:
                evidence = absence_locator(edition, key)
                note(timeline, source, "delete_without_text", key)
            item = make_event(source, sequence, "delete", key, day, evidence, effective=effective)
            if removal is not None and removal[0].disposition is not None:
                item[1]["disposition"] = dict(value=removal[0].disposition, evidence=removal[2])
            events.append(item)
        else:
            events.append(make_event(source, sequence, "change", key, day, target["printed_code"][2], target,
                                     current, effective=effective))
    if proviso is not None and proviso.operation == "withdraw" and target is not None:
        events.append(make_event(source, sequence, "delete", key, proviso.date, edition.supplement,
                                 effective=edition.supplement))
        timeline.withdrawn[key] = proviso.date
    return events


def edition_events(edition, sequence, timeline, final=None):
    source = edition.source
    if sequence == 1:
        found = [make_event(source, sequence, "baseline", key, source.effective, fields["printed_code"][2], fields)
                 for key, fields in edition.rows.items()]
    else:
        by_text = {key_text(key): key for key in set(edition.rows) | set(timeline.history)}
        for item in source.corrections:
            note(timeline, source, "amendment_corrected", by_text[corrected_text(item)])
        for text in edition.carried_corrections:
            note(timeline, source, "annex_value_overridden", by_text[text])
        if edition.own_rows is not None:
            annex = edition.rows
            edition, final = replace(edition, rows=own_targets(edition, timeline)), None
            keys = {key for key in set(annex) | set(edition.rows) | set(timeline.history)
                    if values(annex.get(key)) != values(edition.rows.get(key))
                    or values(state_at(timeline.history.get(key, []), source.effective))
                    != values(edition.rows.get(key))}
            for key in sorted(keys if annex else ()):
                if values(annex.get(key), TOLERATED_FIELDS) != values(edition.rows.get(key), TOLERATED_FIELDS):
                    note(timeline, source, "annex_differs", key)
            keys = {key for key in keys
                    if values(state_at(timeline.history.get(key, []), source.effective))
                    != values(edition.rows.get(key))}
        else:
            keys = set(edition.rows) | {key for key, history in timeline.history.items()
                                        if any(entry[2] is not None for entry in history)}
        found = [item for key in sorted(keys) for item in key_events(edition, sequence, timeline, key, final)]
    deleted = {rule_of(tuple(event["key"].items())) for _, event, _ in found if event["operation"] == "delete"}
    missing = sorted(set(edition.removals) - deleted)
    if missing:
        raise ValueError(f"검토한 삭제 사유에 해당하는 삭제 행이 없습니다 ({source.notice}: {missing[0][1]}).")
    found.sort(key=lambda item: (item[0], item[1]["id"]))
    for day, event, fields in found:
        key = tuple(sorted(event["key"].items()))
        history = timeline.history.setdefault(key, [])
        history.append((day, sequence, None if event["operation"] == "delete" else fields))
        timeline.rules.setdefault(rule_of(key), []).append((day, sequence))
        history.sort(key=lambda entry: entry[:2])
    return [event for _, event, _ in found]


def edition_record(source, sequence, events):
    attachments = sorted(source.attachments, key=lambda item: item.ordinal)
    return dict(id=source.id, notice=source.notice, publisher="mohw", url=source.url,
                issued_date=source.issued, effective_date=source.effective,
                kind="full" if sequence == 1 else "delta", sequence=sequence, parser_version=PARSER_VERSION,
                attachments=[dict(ordinal=item.ordinal, sha256=item.sha256, url=item.url) for item in attachments],
                input_sha256=sha256("".join(item.sha256 for item in attachments).encode()).hexdigest(),
                events=events)


def covered_until():
    day = date(int(VERIFIED_THROUGH[:4]), int(VERIFIED_THROUGH[4:6]), int(VERIFIED_THROUGH[6:]))
    return (day + timedelta(days=1)).strftime("%Y%m%d")


def derive(editions):
    if not editions:
        raise ValueError("원장에 넣을 판이 없습니다.")
    timeline = Timeline({}, {}, set(), {})
    finals = {edition.source.effective: edition.rows for edition in editions if edition.tables}
    records = [edition_record(edition.source, sequence,
                              edition_events(edition, sequence, timeline, finals.get(edition.source.effective)))
               for sequence, edition in enumerate(editions, 1)]
    return records, timeline.exceptions


def folded(text):
    return FOLD_DROP.sub("", compact(text).translate(FOLD))


def amendment_text(edition):
    return "".join(compact(line) for _, lines in edition.amendment for line in lines
                   if not PAGE_LINE.fullmatch(line))


def unquoted_items(part):
    body = part[HEADING.match(part).end():]
    clauses, depth, current = [], 0, ""
    index = 0
    while index < len(body):
        char = body[index]
        depth += char in "([" 
        depth -= char in ")]"
        found = CLAUSE_SPLIT.match(body, index) if depth == 0 else None
        if found:
            clauses.append(current)
            current, index = "", found.end()
            continue
        current += char
        index += 1
    clauses.append(current)
    names = []
    for clause in clauses:
        name = CLAUSE_TAIL.sub("", ANCHOR.sub("", clause))
        name = COLUMN_TAIL.sub("", re.sub(r"^(?:동|같은)항목", "", name))
        if len(name) >= 2 and not NOT_ITEM.fullmatch(name) and not STRUCTURE.match(name):
            names.append(name)
    return names


def directed_items(text):
    starts = [index for index in (text.find("다음과같이개정한다"), text.find("다음과같이정정한다")) if index >= 0]
    if not starts:
        return None, []
    start = min(starts)
    end = text.find("부칙", start)
    found, unread = [], []
    for sentence in re.split(r"(?<=한다)\.", text[start:end if end > 0 else None]):
        whole = WHOLE_ANNEX.search(sentence)
        if whole:
            unread.append(whole.group(0)[:80])
            continue
        marks = list(ANNEX_MARK.finditer(sentence))
        if not marks or (marks[-1].group(1) or marks[-1].group(2)) != "2":
            continue
        part = sentence[marks[-1].start():]
        names = []
        for run in QUOTE_RUN.finditer(part):
            if POSITION_ONLY.match(part, run.end()) or part[run.start() - 1:run.start()] == "중":
                continue
            for name in QUOTED.finditer(run.group(0)):
                if NOT_ITEM.fullmatch(name.group(1)) or re.match(r"으?로", part[run.start() + name.end():]):
                    continue
                names.append(name.group(1))
        if not names and INSTRUCTION.search(part):
            names = [] if QUOTED.search(part) else unquoted_items(part)
            names = names or [name for name in COLUMN_TARGET.findall(part)
                              if not STRUCTURE.match(name) and not NOT_ITEM.fullmatch(name)]
            if not names:
                unread.append(part[:80])
        found.extend(names)
    return found, unread


def event_terms(event):
    key = event["key"]
    patch = {field["name"]: field["value"] for field in event.get("patch", [])}
    item = key["value"] if key["level"] == "material_item" else key["scope"].partition("|")[2]
    code = "" if key["level"] == "material_item" else key["value"]
    return {folded(value) for value in (code, item, patch.get("item") or "", patch.get("code_name") or "") if value}


def text_differences(edition, events):
    notice = edition.source.notice
    if not edition.amendment:
        return {(notice, "amendment_missing", "")}
    text = amendment_text(edition)
    body = folded(text)
    terms = [event_terms(event) for event in events]
    found = {(notice, "event_outside_text", key_text(tuple(event["key"].items())))
             for event, names in zip(events, terms) if not any(name in body for name in names)}
    names, unread = directed_items(text)
    if names is None:
        found.add((notice, "instruction_missing", ""))
    found |= {(notice, "instruction_unread", item) for item in unread}
    for name in names or ():
        value = folded(name)
        if not any(value in term or term in value for names in terms for term in names):
            found.add((notice, "text_without_event", name))
    return found


VALUE_FIELDS = ("copay", "applied_from", "evaluation_cycle", "code_name", "note", "evaluation_round",
                "first_designated", "suspended_from", "non_benefit_from", "prior_points", "prior_points_or_price",
                "prior_price")
TEXT_VALUES = {"evaluation_cycle", "code_name", "note"}
PROSE_COLUMNS = {"본인부담률": "copay", "적용일": "applied_from", "평가주기": "evaluation_cycle", "분류명": "code_name",
                 "중분류명": "code_name", "평가완료차수": "evaluation_round"}
PROSE_VALUE = re.compile(rf"(?P<column>본인부담률|적용일|평가주기|평가완료차수|중분류명|분류명)란?(?:중|을|를)?[{QUOTES}](?P<old>[^{QUOTES}]+)"
                         rf"[{QUOTES}](?:을|를|에서)(?:각각)?[{QUOTES}](?P<new>[^{QUOTES}]+)[{QUOTES}]으?로")
PROSE_TARGET = re.compile(r"목(?:의|중)(.+?)(?:항목|란)?의$")


def prose_values(text):
    start = min([index for index in (text.find("다음과같이개정한다"), text.find("다음과같이정정한다")) if index >= 0],
                default=0)
    end = text.find("부칙", start)
    found = []
    for sentence in re.split(r"(?<=한다)\.", text[start:end if end > 0 else None]):
        for match in PROSE_VALUE.finditer(sentence):
            name = PROSE_COLUMNS[match["column"]]
            prefix = sentence[:match.start()]
            if name == "code_name":
                target = match["old"]
            else:
                quoted = [item.group(1) for item in QUOTED.finditer(prefix)
                          if not NOT_ITEM.fullmatch(item.group(1)) and not prefix[:item.start()].endswith("종전의")]
                unquoted = PROSE_TARGET.search(re.sub(r"[\[［]?별표2(?:의\d+)?[\]］]?", "", prefix))
                target = quoted[-1] if quoted else unquoted.group(1) if unquoted else None
            found.append((target, name, match["new"], match.group(0)))
    return found


def prose_value(name, text):
    text = TRAILING_NOTE.sub("", text)
    if name == "copay":
        found = re.findall(r"(\d{1,3})%", compact(text))
        return ", ".join(sorted(set(found))) if found else rates(text)[1]
    if name == "applied_from":
        return date_value(text)
    return text


def logical_value(fields, name):
    if fields is None:
        return None
    if name == "copay":
        rate = fields.get("copay_rate") or fields.get("copay_rates")
        return ", ".join(sorted(rate.split(", "))) if rate else fields.get("copay_note") or None
    return fields.get(name) or None


def recorded_states(state, events):
    for event in events:
        text = key_text(tuple(event["key"].items()))
        if event["operation"] == "delete":
            state.pop(text, None)
            continue
        if event["operation"] in {"new", "baseline"}:
            state[text] = {"rule": (event["key"]["level"], event["key"]["value"])}
        state[text].update({field["name"]: field["value"] for field in event.get("patch", [])})
    return state


def same_value(name, stated, recorded, item):
    if name not in TEXT_VALUES or recorded is None or stated is None:
        return stated == recorded
    said, kept = folded(stated).casefold(), folded(recorded).casefold()
    return (said == kept or said == f"{folded(item).casefold()}({kept})"
            or said == folded(recorded.rsplit("-", 1)[-1]).casefold())


def row_item(text):
    return text.partition("#")[0].partition("|")[2]


def stated_targets(state, rule, fields):
    keys = [text for text, values in state.items() if values["rule"] == rule]
    item = compact(fields["item"][0]) if "item" in fields else None
    named = [text for text in keys if row_item(text) == item]
    return named or keys


def named_keys(state, target):
    wanted = folded(target).casefold()
    return [text for text, values in state.items()
            if wanted in {folded(row_item(text)).casefold(), folded(values.get("code_name") or "").casefold(),
                          folded(text.rpartition("#")[2]).casefold()}]


def column_targets(edition, state):
    names = {match.group(1) for match in COLUMN_TARGET.finditer(amendment_text(edition))}
    return named_keys(state, names.pop()) if len(names) == 1 else []


def stated_values(edition, state):
    notice = edition.source.notice
    found = {(notice, "table_unread", name) for name in edition.unread_tables}
    said = {}
    for rule, versions in sorted((edition.stated or {}).items()):
        for fields in versions:
            if rule[0] == "column":
                targets = column_targets(edition, state)
                if not targets:
                    found.add((notice, "table_unread", rule[1]))
                    continue
            else:
                targets = stated_targets(state, rule, fields)
            if not targets:
                found.add((notice, "value_row_absent", f"{rule[0]}#{rule[1]}"))
                continue
            plain_fields = {name: value[0] for name, value in fields.items()}
            for name in VALUE_FIELDS:
                if name in plain_fields["columns"]:
                    for text in targets:
                        said.setdefault(text, {}).setdefault(name, []).append(logical_value(plain_fields, name))
    for item in edition.source.corrections:
        if item.quote is not None and corrected_text(item) in state:
            said.setdefault(corrected_text(item), {}).setdefault(item.field, []).append(item.corrected)
    for target, name, new, quote in prose_values(amendment_text(edition)):
        if target is None:
            found.add((notice, "value_unread", quote[:80]))
            continue
        value = prose_value(name, new)
        if name == "code_name":
            keys = [text for text, values in state.items()
                    if same_value(name, value, values.get("code_name"), row_item(text))]
            if not keys:
                found.add((notice, "value_differs", f"{folded(target)}@{name}"))
        else:
            keys = named_keys(state, target)
            if not keys:
                found.add((notice, "value_row_absent", folded(target)))
        for text in keys:
            said.setdefault(text, {}).setdefault(name, []).append(value)
    return found, said


def predecessor(events, before, key):
    deleted = [(event["key"], before[text]) for event in events if event["operation"] == "delete"
               and (text := key_text(tuple(event["key"].items()))) in before]
    same = [fields for other, fields in deleted if (other["level"], other["value"]) == (key["level"], key["value"])]
    renamed = [fields for other, fields in deleted if "|" in key["scope"] and other["scope"] == key["scope"]]
    return same[0] if same else renamed[0] if len(renamed) == 1 else None


def value_differences(edition, events, before, state):
    notice = edition.source.notice
    found, said = stated_values(edition, state)
    for text, names in sorted(said.items()):
        for name, values in sorted(names.items()):
            recorded = logical_value(state[text], name)
            if not all(same_value(name, value, recorded, row_item(text)) for value in values):
                found.add((notice, "value_differs", f"{text}@{name}={recorded or ''}"))
    for event in events:
        if event["operation"] not in {"new", "change"}:
            continue
        text = key_text(tuple(event["key"].items()))
        if text not in state:
            continue
        old = before.get(text) if event["operation"] == "change" else predecessor(events, before, event["key"])
        for name in VALUE_FIELDS:
            value = logical_value(state[text], name)
            if value != logical_value(old, name) and name not in said.get(text, {}):
                found.add((notice, "value_unstated", f"{text}@{name}={value or ''}"))
    return found


def text_check(editions, records, reviewed=TEXT_DIFFERENCES):
    found = set()
    state = {}
    for edition, record in zip(editions, records):
        before = {text: dict(values) for text, values in state.items()}
        recorded_states(state, record["events"])
        if edition is editions[0]:
            continue
        found |= text_differences(edition, record["events"])
        found |= value_differences(edition, record["events"], before, state)
    expected = {item for item in reviewed if item[0] in {edition.source.notice for edition in editions}}
    if found != expected:
        difference = sorted(found ^ expected)
        raise ValueError(f"개정문과 다른 사건이 검토되지 않았습니다 ({difference[:3]}).")
    return [dict(notice=notice, kind=kind, key=key, reason=reviewed[(notice, kind, key)])
            for notice, kind, key in sorted(found)]


def check_exceptions(found, reviewed, notices, label):
    expected = {item for item in reviewed if item[0] in notices}
    if set(found) != expected:
        difference = sorted(set(found) ^ expected)
        raise ValueError(f"검토하지 않은 {label}가 있습니다 ({difference[:3]}).")


def attach_notes(editions, records, remarks=REMARKS):
    notices = {edition.source.notice for edition in editions}
    for remark in remarks:
        if not {remark.notice, *remark.amendments, *remark.annexes} <= notices:
            continue
        references = remark_references(editions, remark)
        fields = [field for record in records if record["notice"] == remark.notice for event in record["events"]
                  if f"{event['key']['scope']}#{event['key']['value']}" == remark.key
                  for field in event.get("patch", []) if (field["name"], field["value"]) == (remark.field, remark.value)]
        if len(fields) != 1:
            raise ValueError(f"주석을 붙일 값을 하나로 찾을 수 없습니다 ({remark.notice}: {remark.key}).")
        fields[0]["note"] = dict(text=remark.text, evidence=[item["evidence"] for item in references["references"]])
    return records


def listing_quotes(editions, listing):
    found = []
    for notice, quote in listing.quotes:
        edition = next(edition for edition in editions if edition.source.notice == notice)
        lines = [(attachment, lines) for attachment, lines in edition.amendment
                 if quote in "".join(compact(line) for line in lines)]
        if len(lines) != 1:
            raise ValueError(f"신설 근거를 찾지 못한 행의 인용 문구를 하나로 특정할 수 없습니다 ({notice}: {listing.key}).")
        found.append(quote_line(edition.source, *lines[0], quote))
    return found


def attach_unsourced(editions, records, listings=UNSOURCED_LISTINGS):
    notices = {edition.source.notice for edition in editions}
    for listing in listings:
        if not {listing.notice, *(notice for notice, _ in listing.quotes)} <= notices:
            continue
        events = [event for record in records for event in record["events"]
                  if f"{event['key']['scope']}#{event['key']['value']}" == listing.key]
        first = [event for record in records if record["notice"] == listing.notice for event in record["events"]
                 if f"{event['key']['scope']}#{event['key']['value']}" == listing.key and event["operation"] == "new"]
        if len(first) != 1 or events[0] is not first[0]:
            raise ValueError(f"신설 근거를 찾지 못한 행이 검토한 판에서 처음 실리지 않습니다 ({listing.notice}: {listing.key}).")
        fields = [field for field in first[0]["patch"] if field["name"] == listing.field]
        if len(fields) != 1:
            raise ValueError(f"주석을 붙일 값을 하나로 찾을 수 없습니다 ({listing.notice}: {listing.key}).")
        fields[0]["note"] = dict(text=listing.text, evidence=[fields[0]["evidence"], *listing_quotes(editions, listing)])
    return records


def assemble(editions, reviewed=REVIEWED_EXCEPTIONS, unsourced=UNSOURCED_LISTINGS):
    records, exceptions = derive(editions)
    records = attach_unsourced(editions, attach_notes(editions, records), unsourced)
    if reviewed is not None:
        check_exceptions(exceptions, reviewed, {edition.source.notice for edition in editions}, "예외 처리")
    return dict(schema_version=1, feed_id=FEED_ID, regime=REGIME, scheme=SCHEME,
                scope="selective-benefit list rows of annex 2 and annex 2-2, keyed by procedure code or material "
                      "class code within the row's item, or by item name for material rows printed without a code; "
                      f"editions listed on law.go.kr and notices posted on the MOHW notice board through {VERIFIED_THROUGH}",
                covered_from=editions[0].source.effective, covered_until=covered_until(), editions=records)


def build_ledger(root):
    return assemble(read_editions(root))


def field_value(fields, name):
    field = fields.get(name)
    return field.value if field is not None else None


def remark_references(editions, remark):
    rule_item = ("material_item", remark.key.partition("#")[0].partition("|")[2])
    rule_code = ("material_class", remark.key.rpartition("#")[2])
    amendments, annexes = [], []
    for edition in editions:
        notice = edition.source.notice
        for key, fields in edition.rows.items():
            if key_text(key) == remark.key and fields.get(remark.field, (None,))[0] == remark.other:
                annexes.append(dict(notice=notice, evidence=fields[remark.field][2]))
        for rule in (rule_item, rule_code):
            for fields in (edition.stated or {}).get(rule, ()):
                if fields.get(remark.field, (None,))[0] == remark.other:
                    amendments.append(dict(notice=notice, evidence=fields[remark.field][2]))
    order = [edition.source.notice for edition in editions if edition.tables]
    first, last = (order.index(notice) for notice in remark.annexes)
    if ([item["notice"] for item in amendments] != list(remark.amendments)
            or [item["notice"] for item in annexes] != order[first:last + 1]):
        raise ValueError(f"주석의 근거 위치가 검토한 판과 다릅니다 ({remark.key}).")
    return dict(key=remark.key, field=remark.field, value=remark.value, notice=remark.notice, other=remark.other,
                text=remark.text, references=amendments + annexes)


def segment_row(notices, segment):
    fields = {field.name: field for field in segment.assignments if field.value is not None}
    scope = segment.key.identity.scope.partition("|")[0]
    rate = fields.get("copay_rate") or fields.get("copay_rates")
    return dict(
        list=LIST_LABELS[scope], state=LIST_STATES[scope], item=fields["item"].value,
        code_name=field_value(fields, "code_name"), printed_code=fields["printed_code"].value,
        list_group=fields["list_group"].value,
        copay_rates=rate.value.split(", ") if rate is not None else [],
        copay_note=field_value(fields, "copay_note"), note=field_value(fields, "note"),
        evaluation_cycle=field_value(fields, "evaluation_cycle"), evaluation_round=field_value(fields, "evaluation_round"),
        applied_from=field_value(fields, "applied_from"), suspended_from=field_value(fields, "suspended_from"),
        non_benefit_from=field_value(fields, "non_benefit_from"),
        notice=notices[segment.evidence.edition_id],
        rate_notice=notices[rate.evidence.edition_id] if rate is not None else None,
        valid_from=segment.key.valid_from, valid_to=segment.key.valid_to, remarks=[field.note.text for field in segment.assignments if field.note is not None],
    )


def delisting_of(notices, segment):
    identity_value = segment.key.identity
    return dict(list=LIST_LABELS[identity_value.scope.partition("|")[0]], notice=notices[segment.evidence.edition_id],
                ended_on=segment.key.valid_from,
                disposition=segment.disposition.value if segment.disposition is not None else None)


def code_events(ledger, level, value):
    found = {}
    for edition in ledger.editions:
        for event in edition.events:
            if (event.key.level, event.key.value) == (level, value):
                found.setdefault(event.key, []).append((event.effective_date or edition.effective_date,
                                                        event.order or 0, event))
    return {key: sorted(items, key=lambda item: item[:2]) for key, items in found.items()}


def unstated_interval(events, day):
    for key, items in events.items():
        effective, _, event = items[0]
        stated = next((field.value for field in event.patch if field.name in STATED_FIELDS and field.value), None)
        previous = max((other_day for other, others in events.items() if other != key
                        for other_day, _, _ in others if other_day < effective), default="")
        if event.operation in {"new", "baseline"} and stated is not None and previous < stated <= day < effective:
            return True
    return False


def unsourced_rows(notices, ledger, events, day, listings):
    keys = {listing.key for listing in listings}
    found = []
    for key, items in events.items():
        effective, _, event = items[0]
        if f"{key.scope}#{key.value}" not in keys or event.operation != "new":
            continue
        fields = {field.name: field for field in event.patch if field.value is not None}
        stated = next((fields[name].value for name in STATED_FIELDS if name in fields), None)
        if stated is None or not stated <= day < effective:
            continue
        edition_id = next(edition.id for edition in ledger.editions if event in edition.events)
        scope = key.scope.partition("|")[0]
        found.append(dict(
            list=LIST_LABELS[scope], state=UNKNOWN_STATE, item=fields["item"].value,
            code_name=field_value(fields, "code_name"), printed_code=fields["printed_code"].value,
            list_group=fields["list_group"].value, copay_rates=[], copay_note=None, note=None, evaluation_cycle=None,
            evaluation_round=None, applied_from=None, suspended_from=None, non_benefit_from=None,
            notice=notices[edition_id], rate_notice=None, valid_from=None, valid_to=effective,
            remarks=[field.note.text for field in event.patch if field.note is not None],
        ))
    return found


def renamed(events, segment):
    return any(other != segment.key.identity and any(
        effective == segment.key.valid_from and event.operation in {"new", "baseline"}
        for effective, _, event in items) for other, items in events.items())


def unconfirmed_delete(ledger, level, value, day, reviewed):
    pending = False
    dated = sorted(((event.effective_date or edition.effective_date, event.order or 0, edition.notice, event)
                    for edition in ledger.editions for event in edition.events
                    if (event.key.level, event.key.value) == (level, value)), key=lambda item: item[:2])
    for effective, _, notice, event in dated:
        if effective > day:
            break
        if event.operation == "delete":
            if (notice, "delete_without_text", f"{event.key.scope}#{event.key.value}") in reviewed:
                pending = True
        else:
            pending = False
    return pending


def selective_benefit_on(ledger, day, code, reviewed=REVIEWED_EXCEPTIONS, unsourced=UNSOURCED_LISTINGS):
    value = normalized_code(code)
    level = code_level(value)
    if level is None:
        raise ValueError(f"알 수 없는 분류번호입니다 ({code}).")
    if not ledger.covered_from <= day < ledger.covered_until or day < CODE_LEVEL_FROM[level]:
        return dict(state=UNKNOWN_STATE, code=value, rows=[], ended=[])
    notices = {edition.id: edition.notice for edition in ledger.editions}
    events = code_events(ledger, level, value)
    if unstated_interval(events, day):
        return dict(state=UNKNOWN_STATE, code=value, rows=[], ended=[])
    active, ended = [], []
    for segment in ledger.replay(day, include_ended=True):
        identity_value = segment.key.identity
        if (identity_value.level, identity_value.value) != (level, value):
            continue
        if segment.status == "ended":
            if segment.disposition is not None or not renamed(events, segment):
                ended.append(delisting_of(notices, segment))
        else:
            active.append(segment_row(notices, segment))
    if not active and unconfirmed_delete(ledger, level, value, day, reviewed):
        return dict(state=UNKNOWN_STATE, code=value, rows=[], ended=[])
    active += unsourced_rows(notices, ledger, events, day, unsourced)
    states = sorted({row["state"] for row in active})
    return dict(state=" · ".join(states) if states else NOT_LISTED, code=value, rows=active,
                ended=sorted(ended, key=lambda item: item["ended_on"]))
