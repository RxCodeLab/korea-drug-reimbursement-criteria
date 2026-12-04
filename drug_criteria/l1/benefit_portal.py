import hashlib
import re
from collections import defaultdict
from datetime import datetime

from drug_criteria.infra.common import validate_credential_fields
from drug_criteria.l1.benefit_patch import align_omissions, annex_matches, body_key
from drug_criteria.l1.benefit_records import item_id, item_key, key_text, make_revision
from drug_criteria.l1.benefit_records import flag_uncertainty
from drug_criteria.parsing.benefit import OMISSION


HIRA_DATE = r"(\d{4})[.년/-]\s*(\d{1,2})[.월/-]\s*(\d{1,2})\s*[.일]?"


HIRA_REFERENCE = re.compile(r"(?:제\s*)?(\d{4}-\d+)\s*호?[^\n]{0,30}?" + HIRA_DATE + r"\s*(?:[:：]\s*)?시행")


HIRA_EFFECTIVE = re.compile(HIRA_DATE + r"\s*시행")


HIRA_EFFECTIVE_LABEL = re.compile(
    r"(?m)^[ \t]*[*※■□☞(]?[ \t]*(?:고시\s*)?시행\s*(?:일자|일)\s*[:：]\s*" + HIRA_DATE)


HIRA_PRIOR_HEADING = re.compile(r"(?m)^[ \t]*[■□◆☞※]\s*변경\s*전\s*고시")


HIRA_METADATA = re.compile(r"(?m)^[ \t]*(?:[■□◆☞※]\s*(?:고시\s*)?(?:신설|변경|개정|삭제|관련|시행|고시번호)|"
                           r"\([^\n]*" + HIRA_DATE + r"\s*시행[^\n]*\)|[-=]{10,}[ \t]*$)")


HIRA_FULL = re.compile(r"(?m)^[ \t]*[■□◆]\s*(?:고시\s*)?(?:신설\s*/\s*개정|신설|개정|변경)\s*전체\s*내용\s*[:：]?\s*$")


HIRA_SUCCESSOR = re.compile(r"(?m)^[ \t]*(?:(?:동|해당|본)\s*(?:고시|기준)(?:는|은)|[☞※→])[^\n]*"
                            r"(?P<action>변경|개정|삭제|폐지)\s*(?:되|됨|\)|$)")


BENEFIT_CATEGORY = {"행위", "치료재료", "행위 및 치료재료", "일반사항", "요양병원",
                    "질병군", "수가", "미분류", "행위,약제"}


def hira_date(parts):
    try:
        return datetime(*map(int, parts)).strftime("%Y%m%d")
    except ValueError:
        return None


def parse_portal(row, payload, versions):
    from drug_criteria.parsing.hira_drug import LIST_NOTICE as NOTICE, Popup

    validate_credential_fields(row)
    html = payload.decode("utf-8")
    validate_credential_fields(html)
    popup = Popup()
    popup.feed(html)
    title = popup.text("title")
    view = popup.text("view").replace("\r", "")
    basis = NOTICE.search(row["basis"])
    number = basis[1] if basis else None
    version = versions.get(number)
    successors = []
    for banner in HIRA_SUCCESSOR.finditer(view):
        ref = HIRA_REFERENCE.search(banner[0])
        if ref and (end := hira_date(ref.groups()[1:])):
            successors.append({"notice_no": ref[1], "effective": end, "action": banner["action"]})
    if successors:
        last = list(HIRA_SUCCESSOR.finditer(view))[-1]
        view = view[last.end():].lstrip()
        divider = re.search(r"(?m)^[=-]{10,}[ \t]*\n", view)
        if divider and divider.end() < 400:
            view = view[divider.end():]
    prior_section = HIRA_PRIOR_HEADING.search(view)
    current_view = view[:prior_section.start()] if prior_section else view
    predecessor = None
    prior_text = ""
    if prior_section:
        prior = view[prior_section.end():]
        heading, _, prior_text = prior.partition("\n")
        if ref := HIRA_REFERENCE.search(heading):
            predecessor = {"notice_no": ref[1], "effective": hira_date(ref.groups()[1:])}
        prior_text = re.sub(r"^\s*[■□◆]\s*변경\s*전\s*고시\s*내용\s*:?\s*", "", prior_text)
        prior_text = HIRA_METADATA.split(prior_text.strip(), maxsplit=1)[0].strip()
    references = [hira_date(ref.groups()[1:]) for ref in HIRA_REFERENCE.finditer(current_view) if ref[1] == number]
    references.extend(hira_date(m.groups()) for m in HIRA_EFFECTIVE_LABEL.finditer(current_view))
    references.extend(hira_date(m.groups()) for line in current_view.splitlines()
                      if (m := re.fullmatch(r"[ \t]*\(\s*" + HIRA_EFFECTIVE.pattern + r"\s*\)[ \t]*", line)))
    dates = {date for date in references if date}
    known_date = next(iter(dates)) if len(dates) == 1 else None
    date = known_date or (version["시행일자"] if version and not dates else None)
    full_heading = HIRA_FULL.search(current_view)
    body = current_view[full_heading.end():] if full_heading else current_view
    body = body.lstrip()
    markers = [match.start() for pattern in (HIRA_METADATA, HIRA_EFFECTIVE_LABEL)
               if (match := pattern.search(body))]
    if markers:
        body = body[:min(markers)]
    body = re.sub(r"\n(?:[ \t]*\n){2,}", "\n\n", body).strip()
    missing = []
    if not title or portal_title_key(row, title) != portal_title_key(row, row["list_title"]):
        missing.append("목록과 팝업 제목 불일치")
    if not body or OMISSION.search(body) or re.match(r"^[■☞※<]", body):
        missing.append("팝업의 완전한 기준 본문 미확인")
    if not number:
        missing.append("고시 번호 미확인")
    if not date:
        missing.append("시행일 미확인")
    source = {"publisher": "건강보험심사평가원", "notice_no": number,
              "issued": version["발령일자"] if version else None, "posted": row["mtgHmeDd"],
              "url": row["url"], "attachment_sha256": hashlib.sha256(payload).hexdigest(),
              "locator": {"popup_id": row["id"], "list_row": row["row"], "field": "view"},
              "date_basis": "portal_effective" if known_date else "mohw_notice" if date else None}
    if posting := re.search(r"게시일\s*" + HIRA_DATE, popup.text("writer")):
        source["posted"] = hira_date(posting.groups())
        source["posted_basis"] = "portal_writer"
    else:
        source["posted_basis"] = "portal_row_key"
    if not date:
        source["start_unknown"] = True
    if missing:
        source.update(partial=True, unresolved=missing)
    return dict(row, title=title or row["list_title"], text=body, effective=date,
                successors=successors, predecessor=predecessor, prior_text=prior_text, source=source)


def portal_title_key(row, title):
    key = key_text(title)
    return key.removeprefix("[일반사항]") if row["category"] == "일반사항" else key


def category_matches(row, identity):
    category = row["category"]
    if not identity["path"]:
        return False
    path = key_text(identity["path"][0])
    if category == "행위 및 치료재료":
        return "행위" in path or "치료재료" in path
    if category == "행위":
        return "치료재료" not in path and "약제" not in path
    return category == "미분류" or key_text(category) in path or category == "일반사항"


NOTICE_CELL = "notice_old_cell"


SUCCESSOR_CELL = "successor_old_cell"


TITLE_CANDIDATE = "title_category_candidate"


CORROBORATED = {NOTICE_CELL, SUCCESSOR_CELL}


def cell_matches(template, text):
    return bool(re.search(r"[가-힣A-Za-z0-9]", OMISSION.sub("", template))
                and align_omissions(template, text) is not None)


def portal_evidence(documents, rows):
    """Crosswalk popup evidence via a unique section/item/title key and notice or clause evidence."""
    targets = defaultdict(list)
    for doc in documents:
        for entry in doc["entries"]:
            for side, identity in (("new", entry), ("old", entry["old_identity"])):
                if identity:
                    targets[key_text(identity["제목"])].append((item_key(identity), entry, identity, side))
    index = defaultdict(list)
    unmatched = []
    for row in rows:
        candidate_titles = targets[portal_title_key(row, row["title"])]
        candidates = [(key, entry, side) for key, entry, identity, side in candidate_titles
                      if category_matches(row, identity)]
        by_notice = {key for key, entry, side in candidates
                     if entry["source"]["notice_no"] == row["source"]["notice_no"]
                     and side == "new" and entry["action"] != "삭제"
                     and (annex_matches(entry["new_text"], row["text"])
                          or cell_matches(entry["old_text"], row.get("prior_text", ""))
                          or cell_matches(entry.get("operative_text", ""), row["text"]))}
        successor_targets = [(key, entry) for key, entry, side in candidates if side == "old"
                             and any(entry["source"]["notice_no"] == ref["notice_no"]
                                     for ref in row["successors"])]
        successor_matches = defaultdict(set)
        for key, entry in successor_targets:
            if cell_matches(entry["old_text"], row["text"]):
                successor_matches[key].add(entry["source"]["notice_no"])
        by_successor = set(successor_matches)
        anchors = by_notice | by_successor
        keys = anchors or {key for key, _, _ in candidates}
        if len(keys) == 1:
            key = keys.pop()
            grade = NOTICE_CELL if key in by_notice else SUCCESSOR_CELL if key in by_successor else TITLE_CANDIDATE
            index[key].append(dict(row, source=dict(row["source"], evidence_grade=grade),
                                   corroborated_successors=sorted(successor_matches[key])))
        else:
            if len(keys) > 1:
                row = dict(row, source=dict(row["source"], candidate_keys=sorted(keys)))
            unmatched.append((row, "중복 항목 키" if keys else "복지부 항목 키 없음"))
    return index, unmatched


def portal_baseline(rows, entry, date):
    number = entry["source"]["notice_no"]
    candidates = [row for row in rows if row["source"].get("evidence_grade") in CORROBORATED
                  and row["effective"] and row["effective"] < date
                  and not row["source"].get("partial")
                  and not any(row["effective"] < ref["effective"] < date for ref in row["successors"])
                  and (align_omissions(entry["old_text"], row["text"]) is not None
                       or any(ref["notice_no"] == number and ref["effective"] == date
                              for ref in row["successors"]))]
    if not candidates:
        return None
    latest = max(row["effective"] for row in candidates)
    candidates = [row for row in candidates if row["effective"] == latest]
    return candidates[0] if len({body_key(row["text"]) for row in candidates}) == 1 else None


def reconcile_portal(histories, portal_aliases, portal_index, documents, observations):
    by_item = defaultdict(dict)
    for key, rows in portal_index.items():
        identifier = portal_aliases.get(key, item_id(key))
        if histories.get(identifier):
            by_item[identifier].update((row["id"], row) for row in rows)
    versions = {doc["version"]["발령번호"]: doc["version"] for doc in documents}
    reconciliation = []
    for identifier, indexed in sorted(by_item.items()):
        history = histories[identifier]
        initial = history[-1]
        if not initial["valid_from"]:
            continue
        rows = list(indexed.values())
        claims = [(row["effective"], row["source"]["notice_no"], False, row) for row in rows]
        claims.extend((ref["effective"], ref["notice_no"], True, row)
                      for row in rows for ref in row["successors"])
        for date, number, banner, row in sorted(
                claims, key=lambda claim: (claim[0] or "", claim[2], claim[3]["id"])):
            source = row["source"]
            grade = source["evidence_grade"]
            exact = next((revision for revision in history if date and number and date == revision["valid_from"]
                          and number == revision["source"]["notice_no"]), None)
            event = {"id": row["id"], "item_id": identifier, "effective": date, "notice_no": number,
                     "evidence_grade": grade, "successor_banner": banner}
            corroborated = (number in row["corroborated_successors"] if banner else grade == NOTICE_CELL)
            if exact:
                outcome = "review_lead"
                body_confirmed = (not banner and grade in CORROBORATED and not source.get("partial")
                                  and cell_matches(exact["text"], row["text"]))
                if (banner and corroborated) or body_confirmed:
                    outcome = ("uncertain" if exact["source"].get("unverified_from", "99999999") <= date
                               else "applied")
                event.update(outcome=outcome, revision_id=exact["revision_id"])
                if outcome == "review_lead":
                    event["date_notice_coincidence"] = True
                reconciliation.append(event)
                continue
            if not date or not number or date <= initial["valid_from"] or number == initial["source"]["notice_no"]:
                if not corroborated:
                    reconciliation.append(dict(event, outcome="review_lead"))
                continue

            tail = history[-1]
            prior = {"notice_no": tail["source"]["notice_no"], "effective": tail["valid_from"]}
            prior_row = next((other for other in rows
                              if other["source"]["notice_no"] == prior["notice_no"]
                              and other["effective"] == prior["effective"]
                              and cell_matches(tail["text"], other["text"])), None)


            if (not banner and number not in versions and date > tail["valid_from"]
                    and tail["status"] == "in_force"
                    and tail["source"].get("unverified_from", "99999999") >= date
                    and source.get("date_basis") == "portal_effective" and not source.get("partial")
                    and row.get("predecessor") == prior
                    and (cell_matches(tail["text"], row.get("prior_text", "")) or prior_row)
                    and body_key(row["text"]) != body_key(tail["text"])):
                evidence = dict(source, evidence_grade=NOTICE_CELL, item=tail["source"]["item"],
                                portal_predecessor=prior, previous_revision=tail["revision_id"])
                if prior_row:
                    evidence["previous_popup"] = prior_row["source"]
                entry = {"제목": tail["title"], "path": tail["path"]}
                revision = make_revision(identifier, entry, date, row["text"], "변경", evidence)
                revision["supersedes"] = tail["revision_id"]
                tail["valid_to"] = date
                history.append(revision)
                event.update(outcome="applied_portal", revision_id=revision["revision_id"],
                             evidence_grade=NOTICE_CELL)
            elif not corroborated:
                event.update(outcome="review_lead")
            elif date > tail["valid_from"] and tail["status"] == "in_force":
                flag_uncertainty(tail, date)
                tail["source"].setdefault("later_portal_evidence", []).append(event.copy())
                warning_source = (dict(source, notice_no=number, portal_notice_no=source["notice_no"],
                                       issued=versions[number]["발령일자"]) if banner else source)
                tail.setdefault("validity_warnings", []).append({
                    "kind": "unapplied_amendment", "effective": date, "source": warning_source,
                })
                event.update(outcome="uncertain", revision_id=tail["revision_id"])
                if not banner:
                    observation_source = dict(source, partial=True,
                        unresolved=[*source.get("unresolved", []), "후속 고시의 적용 범위 또는 본문 미확인"],
                        observation_kind="portal_later_notice")
                    observations.append(make_revision(identifier, {"제목": row["title"], "path": tail["path"]},
                                                      date, row["text"], "변경", observation_source))
            else:
                event.update(outcome="superseded", revision_id=tail["revision_id"])
            reconciliation.append(event)
    return reconciliation


def add_portal_only(unmatched, observations):
    for row, reason in unmatched:

        if row["category"] not in BENEFIT_CATEGORY:
            continue
        path = [row["category"]] if row["category"] != "미분류" else []
        identifier = item_id(("hira", row["id"]))
        end = min((ref["effective"] for ref in row["successors"]
                   if not row["effective"] or ref["effective"] > row["effective"]), default=None)
        source = dict(row["source"], identity_unknown=True, partial=True,
                      observation_kind="portal_unlinked",
                      unresolved=[*row["source"].get("unresolved", []), reason],
                      successors=row["successors"], baseline_origin="hira", earlier_history_unknown=True)
        revision = make_revision(identifier, {"제목": row["title"], "path": path},
                                 row["effective"], row["text"], "baseline", source)
        revision["valid_to"] = end
        observations.append(revision)
