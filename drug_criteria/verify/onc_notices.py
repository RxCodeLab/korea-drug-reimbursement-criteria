import json
from collections import defaultdict
from datetime import date, timedelta

from drug_criteria.contracts.coverage_dates import parse_date
from drug_criteria.contracts.ledger import ledger_from_json
from drug_criteria.contracts.onc_scope import BASELINE_NOTICE, additions, item_caps, resolutions
from drug_criteria.contracts.onc_titles import item_parts
from drug_criteria.infra.common import validate_credential_fields


LEDGER_NAME = "ledgers/hira_onc_notices.json"
FEED_ID = "hira:onc:notices"
OPERATION_LABELS = {"new": "문구 시행", "change": "변경", "delete": "삭제"}
RESTATEMENTS = frozenset({"2014-238"})
RESTATED_LABEL = "전부개정 문구 시행"
CORROBORATION_LABEL = "문구 재수록"
PRIMARY_KINDS = frozenset({"최초 수록", "문구 시행", RESTATED_LABEL, "변경"})
SUCCESSOR_SCOPES = {("Ⅰ/40/28", "Ⅰ/10/4.유지요법(maintenance)/3"): "유지요법만 해당"}
UNPROVED_NOTE = "공고 원문에서 현재 문구를 처음 시행한 공고를 하나로 확정하지 못했습니다"


def previous_day(value):
    parse_date(value)
    day = date(int(value[:4]), int(value[4:6]), int(value[6:])) - timedelta(days=1)
    return day.strftime("%Y%m%d")


def latest_texts(path):
    texts = {}
    if path.is_file():
        for line in path.read_text(encoding="utf-8").splitlines():
            if line:
                row = json.loads(line)
                texts[row["item_id"]] = row["text"]
    return texts


def board_notices(path):
    if not path.is_file():
        return None
    return [(row["id"], row.get("notice_no"), sorted(row.get("effective_dates") or [row.get("listed_date") or row["posted"]]))
            for row in json.loads(path.read_text(encoding="utf-8"))]


def collected_on(path):
    return str(json.loads(path.read_text(encoding="utf-8"))["last_success_date"]) if path.is_file() else None


def reconciliation(path, as_of, board=()):
    if not path.is_file() or board is None:
        return None, {}
    records = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]
    items = path.with_name("hira_onc.jsonl")
    rows = [json.loads(line) for line in items.read_text(encoding="utf-8").splitlines() if line] if items.is_file() else []
    by_scope, open_notices = resolutions(records, latest_texts(items))
    booklet = min((row["valid_from"] for row in rows if row.get("action") == "baseline"), default=None)
    reconciled = {record.get("id"): record["valid_from"] for record in records}
    open_from = [record["valid_from"] for record in open_notices]
    for notice_id, notice_no, dates in board:
        if notice_no == BASELINE_NOTICE or not booklet:
            continue
        open_from += [day for day in dates if day >= booklet and reconciled.get(notice_id) != day]
    checked = min(as_of, previous_day(min(open_from))) if open_from else as_of
    return checked, item_caps(records, by_scope, latest_texts(items), item_parts)


def reconciled_through(path, as_of, board=()):
    return reconciliation(path, as_of, board)[0]


def board_checked_on(path, collected):
    try:
        checked = json.loads(path.read_text(encoding="utf-8")).get("onc_board_checked_on")
    except FileNotFoundError:
        checked = None
    if checked:
        parse_date(checked)
        return min(checked, collected)
    return previous_day(collected)


def proof_horizon(data, as_of):
    collected = collected_on(data / "collection.json")
    if not collected:
        return None, {}
    checked = board_checked_on(data / "raw_hira" / "listings.json", collected)
    return reconciliation(data / "items" / "hira_onc.reconciliation.jsonl", min(as_of, checked),
                          board_notices(data / "raw_hira" / "onc.json"))


def notice_additions(data, latest):
    path = data / "items" / "hira_onc.reconciliation.jsonl"
    if not path.is_file():
        return {}
    records = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]
    found = {}
    for item, added in additions(records, {item: row["text"] for item, row in latest.items()}).items():
        if added["sibling"] is None:
            raise ValueError(f"항암 공고 신설 요법의 분류를 정하지 못했습니다 ({item})")
        found[item] = {"title": added["title"], "path": latest[added["sibling"]]["path"][:3]}
    return found


def placeholder(fields):
    return any(field.name == "listed" for field in fields)


def corroborating(fields):
    return any(field.name == "wording" and field.value == "restated" for field in fields)


def intervals(steps):
    runs, current, ended = [], None, None
    for effective, operation in sorted(steps):
        if operation in {"new", "change"}:
            if ended is not None:
                ended[1] = effective
                runs.append(ended)
                ended = None
            if current is None:
                current = [effective, None]
        elif operation in {"delete", "gap"}:
            if current is not None:
                current[1] = effective
                runs.append(current)
                current = None
            if operation == "delete" and ended is None:
                ended = [effective, None, "종료"]
    runs += [span for span in (current, ended) if span is not None]
    return sorted(runs, key=lambda span: span[0])


def notice_history(data, origins, as_of, path=None):
    path = path or data / LEDGER_NAME
    if not path.is_file():
        return None
    raw = validate_credential_fields(json.loads(path.read_text(encoding="utf-8")))
    ledger = ledger_from_json(**raw)
    if ledger.feed_id != FEED_ID:
        raise ValueError("항암요법 공고 원장 식별자가 올바르지 않습니다")
    for edition in ledger.editions if origins is not None else ():
        for attachment in edition.attachments:
            if (edition.url, attachment.sha256, None) not in origins:
                raise ValueError(f"항암요법 공고 원장의 첨부가 수집 원본과 일치하지 않습니다 ({edition.notice})")
    as_of = min(as_of, previous_day(ledger.covered_until))
    checked, caps = proof_horizon(data, as_of)
    editions = {edition.id: edition for edition in ledger.editions}
    board = data / "raw_hira" / "onc.json"
    addenda = ({row["id"]: row.get("effective_dates") or [] for row in json.loads(board.read_text(encoding="utf-8"))}
               if board.is_file() else {})
    for edition in ledger.editions:
        for event in edition.events:
            if event.first_listing is not None:
                cited = event.first_listing.evidence.edition_id
                if addenda.get(cited, [editions[cited].effective_date]) != [event.first_listing.date]:
                    raise ValueError(f"항암요법 공고 원장의 최초 수록일이 인용 공고의 시행일과 다릅니다 ({event.id})")
    removed = {(event.key.value, event.effective_date or edition.effective_date)
               for edition in ledger.editions for event in edition.events if event.operation == "delete"}
    items = data / "items" / "hira_onc.jsonl"
    for line in items.read_text(encoding="utf-8").splitlines() if items.is_file() else ():
        row = json.loads(line) if line else {}
        if row.get("action") == "삭제" and row["valid_from"] <= as_of and (row["item_id"], row["valid_from"]) not in removed:
            raise ValueError(f"항암요법 공고 원장에 대사된 삭제가 없습니다 ({row['item_id']} {row['valid_from']})")
    events = {event.id: event for edition in ledger.editions for event in edition.events}
    steps = defaultdict(list)
    operations = defaultdict(list)
    firsts = {}
    digests = {}
    by_notice = {edition.notice: edition for edition in ledger.editions}
    deleted_by = {(event.key.value, event.effective_date or edition.effective_date): field.value
                  for edition in ledger.editions for event in edition.events for field in event.patch
                  if field.name == "deleted_by"}
    for edition in ledger.editions:
        for event in edition.events:
            effective = event.effective_date or edition.effective_date
            if effective > as_of or placeholder(event.patch):
                continue
            digests[event.key.value, effective] = event.evidence.attachment, event.evidence.sha256
            operations[event.key.value].append((effective, event.operation))
            start = effective
            if event.operation == "new" and event.first_listing is not None and event.first_listing.date < effective:
                start = event.first_listing.date
                operations[event.key.value].append((start, "new"))
                if event.first_listing.until and event.first_listing.until < effective:
                    operations[event.key.value].append((event.first_listing.until, "gap"))
                digests.setdefault((event.key.value, start), (event.first_listing.evidence.attachment,
                                                              event.first_listing.evidence.sha256))
            first = firsts.get(event.key.value)
            if first is None or start < first[0]:
                firsts[event.key.value] = (start, event.operation == "new" and event.first_listing is not None
                                           and event.first_listing.date == start)
            if event.first_listing is not None:
                listing = editions[event.first_listing.evidence.edition_id]
                if listing.id != edition.id:
                    steps[event.key.value].append({
                        "effective_date": event.first_listing.date, "notice": listing.notice,
                        "url": listing.url, "kind": "최초 수록"})
            source = by_notice.get(deleted_by.get((event.key.value, effective)), edition) \
                if event.operation == "delete" else edition
            steps[event.key.value].append({
                "effective_date": effective, "notice": source.notice, "url": source.url,
                "kind": CORROBORATION_LABEL if corroborating(event.patch)
                else RESTATED_LABEL if event.operation == "new" and edition.notice in RESTATEMENTS
                else OPERATION_LABELS[event.operation],
                **({"disposition": event.disposition.value} if event.disposition else {}),
                **({"successor": event.disposition.successor} if event.disposition and event.disposition.successor
                   else {}),
                **({"successor_scope": SUCCESSOR_SCOPES[event.key.value, event.disposition.successor]}
                   if event.disposition and (event.key.value, event.disposition.successor) in SUCCESSOR_SCOPES
                   else {})})
    current = {}
    for segment in ledger.replay(as_of, include_ended=True):
        if segment.status != "ended" and placeholder(segment.assignments):
            continue
        edition = editions[segment.evidence.edition_id]
        value = segment.key.identity.value
        history = sorted(steps[value], key=lambda step: step["effective_date"])
        started = events[segment.event_id]
        listed = started.first_listing is not None and started.first_listing.date == segment.key.valid_from
        cap = caps.get(value)
        primary = [step for step in history if step["kind"] in PRIMARY_KINDS]
        start = segment.key.valid_from
        if corroborating(segment.assignments) and primary:
            edition = next(item for item in ledger.editions if item.notice == primary[-1]["notice"])
            start = primary[-1]["effective_date"]
        entry = {"notice": edition.notice, "url": edition.url, "valid_from": start,
                 "valid_to": None, "history": history,
                 "checked_through": min(checked, cap) if checked and cap else checked,
                 "intervals": intervals(operations[value]),
                 "earlier_unknown": not (firsts[value][1] if value in firsts else started.operation == "new" and listed)}
        if segment.status == "ended":
            kept = [step for step in history if step["kind"] in {"문구 시행", RESTATED_LABEL, "변경", "최초 수록"}]
            if kept:
                entry.update(notice=kept[-1]["notice"], url=kept[-1]["url"], valid_from=kept[-1]["effective_date"],
                             valid_to=segment.key.valid_from)
            else:
                entry.update(valid_from=None, valid_to=segment.key.valid_from, earlier_unknown=True, deleted_only=True,
                             intervals=[])
        entry["attachment"], entry["sha256"] = digests.get((value, entry["valid_from"] or entry["valid_to"]),
                                                           (segment.evidence.attachment, segment.evidence.sha256))
        current[value] = entry
    return current
