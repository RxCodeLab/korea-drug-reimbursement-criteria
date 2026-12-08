import re
from collections import defaultdict

from drug_criteria.contracts.ledger_successions import checked_successions, successor_source
from drug_criteria.infra.common import validate_credential_fields
from drug_criteria.l1.benefit_effective import (
    apply_deferred,
    deferred_comparison,
    effective_plan,
    prepare_deferred,
    split_effective_text,
)
from drug_criteria.l1.benefit_patch import (
    align_omissions,
    annex_matches,
    apply_clause_patch,
    corroborates_successor,
    instruction_patch,
    operative_annex_matches,
)
from drug_criteria.l1.benefit_portal import (
    CORROBORATED,
    TITLE_CANDIDATE,
    add_portal_only,
    hira_date,
    portal_baseline,
    portal_evidence,
    reconcile_portal,
)
from drug_criteria.l1.benefit_records import (
    SERIES,
    flag_uncertainty,
    item_id,
    item_key,
    key_text,
    make_revision,
    notice_entries,
    observed_source,
    record_issue,
    revision_id,
)
from drug_criteria.parsing.benefit import OMISSION, instruction_targets
from drug_criteria.sources.law.benefit import notice_order


def complete_amendment(entry, previous, rows, date, following, instructions):
    new = entry["new_text"]
    if not OMISSION.search(new) or entry["action"] == "삭제":
        return new, {}
    if entry.get("operative_text") and operative_annex_matches(entry, entry["operative_text"]):
        return entry["operative_text"], {
            "clause_evidence": dict(entry["source"], locator=entry["operative_locator"]),
            "patch_method": "operative_annex"}
    if replacement := instruction_patch(entry, previous, instructions):
        return replacement
    if previous and not (previous["source"].get("partial") or previous["source"].get("end_unknown")):
        patched = apply_clause_patch(entry["old_text"], new, previous["text"])
        if patched is not None:
            return patched, {"clause_evidence": previous["source"], "patch_method": "prior_clauses"}
    if entry["old_text"] and not OMISSION.search(entry["old_text"]):
        patched = apply_clause_patch(entry["old_text"], new, entry["old_text"])
        if patched is not None:
            return patched, {"clause_evidence": dict(entry["source"], locator=entry["locator"]["old"]),
                             "patch_method": "same_notice_old_cell"}
    matches = [row for row in rows if row["source"].get("evidence_grade") in CORROBORATED
               and (row["effective"] == date or row["source"].get("date_basis") == "mohw_notice")
               and row["source"]["notice_no"] == entry["source"]["notice_no"]
               and not row["source"].get("partial") and annex_matches(new, row["text"])]
    if len(matches) == 1:
        return matches[0]["text"], {"clause_evidence": matches[0]["source"], "patch_method": "same_notice_portal"}

    if following and previous and previous["source"].get("publisher") == "건강보험심사평가원":
        evidence = previous["source"].get("successors", [])
        if (any(ref["notice_no"] == entry["source"]["notice_no"] and ref["effective"] == date for ref in evidence)
                and align_omissions(new, following["old_text"]) is not None
                and item_key(following["old_identity"]) == item_key(entry)
                and corroborates_successor(entry, previous, following)):
            return following["old_text"], {"clause_evidence": following["source"],
                                           "patch_method": "successor_comparison"}
    return None, {}


def prior_key(aliases, histories, old_key, entry):
    if not old_key[0]:
        return None
    candidates = set()
    for key, identifier in aliases.items():
        if (key[2] != old_key[2] or key == old_key or key[1] and old_key[1] and key[1] != old_key[1]
                or not key[0] or key[0][0].split(".", 1)[0] != old_key[0][0].split(".", 1)[0]):
            continue
        previous = histories[identifier][-1]
        old_comparison = re.sub(r"(?m)^[ \t]*<신\s*설>[ \t]*$", "", entry["old_text"])
        old_comparison = re.sub(r"(?m)^(\s*[가-힣][.)][ \t]*)생략[ \t]*$", r"\1<생략>", old_comparison)
        if (previous["status"] == "in_force" and not previous["source"].get("partial")
                and annex_matches(old_comparison, previous["text"])):
            candidates.add(key)
    return next(iter(candidates)) if len(candidates) == 1 else None




def same_text(left, right):
    return bool(left.strip()) and re.sub(r"[·・･ㆍ]", "", key_text(left)) == re.sub(r"[·・･ㆍ]", "", key_text(right))


MERGED_FIELDS = ("notice_no", "sequence", "attachment_ordinal", "attachment_sha256", "locator", "url",
                 "patch_method", "clause_evidence")


def merged_source(tail):
    return {"revision_id": tail["revision_id"], "valid_from": tail["valid_from"],
            **{key: tail["source"][key] for key in MERGED_FIELDS if key in tail["source"]}}


def plain(value):
    if isinstance(value, dict):
        return {key: plain(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [plain(item) for item in value]
    return value


def merge_history(histories, claim, url):
    predecessor, successor, end = claim["predecessor"]["item_id"], claim["successor"]["item_id"], claim["end"]
    history, following = histories[predecessor], histories[successor]
    observed = [row for row in following if not row["valid_from"]]
    dated = [row for row in following if row["valid_from"]]
    last = history[-1]
    if (following[:len(observed)] != observed or not dated or dated[0]["valid_from"] != end
            or any(row["valid_to"] != end or not same_text(row["text"], last["text"]) for row in observed)):
        raise ValueError(f"검토한 보험급여 항목 병합 근거가 원장과 일치하지 않습니다 ({predecessor})")
    renamed = {row["revision_id"]: revision_id(successor, row["valid_from"], row["text"]) for row in history}
    for row in history:
        row["item_id"] = successor
        row["revision_id"] = renamed[row["revision_id"]]
        row["supersedes"] = renamed.get(row["supersedes"], row["supersedes"])
        source = row["source"]
        if source.get("merged_from") in renamed:
            source["merged_from"] = renamed[source["merged_from"]]
        if source.get("merged_source", {}).get("revision_id") in renamed:
            source["merged_source"]["revision_id"] = renamed[source["merged_source"]["revision_id"]]
    evidence = claim["evidence"]
    last["source"]["merged_key"] = {
        "item_id": predecessor, "effective": end, "reviewed_on": claim["reviewed_on"],
        **{key: evidence[key] for key in sorted(evidence)}, **({"url": url} if url else {}),
    }
    dated[0]["supersedes"] = last["revision_id"]
    dated[0]["source"].pop("baseline_missing", None)
    histories[successor] = history + dated
    del histories[predecessor]
    return dated


def end_successions(histories, documents, claims):
    by_sequence = {document["version"]["행정규칙일련번호"]: document for document in documents}
    for claim in checked_successions(claims, SERIES):
        evidence, predecessor, end = claim["evidence"], claim["predecessor"], claim["end"]
        successor = claim["successor"]["item_id"]
        document = by_sequence.get(evidence["sequence"])
        if document is None and predecessor["item_id"] not in histories:
            continue
        document = document or {"version": {}, "entries": []}
        history, following = histories.get(predecessor["item_id"]), histories.get(successor)
        last = history[-1] if history else None
        entries = [entry for entry in document["entries"]
                   if entry["source"]["attachment_ordinal"] == evidence["attachment_ordinal"]
                   and entry["source"]["attachment_sha256"] == evidence["attachment_sha256"]
                   and plain(entry["locator"].get("old")) == evidence["locator"]]
        if (evidence["role"] != "comparison" or len(entries) != 1
                or (document["version"].get("발령번호"), document["version"].get("시행일자")) != (evidence["notice_no"], end)
                or not entries[0]["old_identity"] or item_id(item_key(entries[0]["old_identity"])) != successor
                or not last or last["status"] != "in_force" or last["valid_to"] not in (None, end)
                or (last["source"]["notice_no"], last["valid_from"]) != (predecessor["notice_no"], predecessor["valid_from"])
                or not same_text(entries[0]["old_text"], last["text"]) or not following):
            raise ValueError(f"검토한 보험급여 승계 근거가 원장과 일치하지 않습니다 ({predecessor['item_id']})")
        revision = next((row["revision_id"] for row in following if row["valid_from"] == end), None)
        if claim["treatment"] == "merge":
            following = merge_history(histories, claim, entries[0]["source"].get("url"))
        last["valid_to"] = end
        source = last["source"]
        if claim["treatment"] == "rename":
            source["successor"] = successor_source(claim, revision, entries[0]["source"].get("url"))
        pending = source.get("unverified_from")
        if pending and pending >= end:
            del source["unverified_from"]
            source.pop("end_unknown", None)
            covering = [row for row in following if row["valid_from"] and row["valid_from"] <= pending
                        and (row["valid_to"] is None or pending < row["valid_to"])]
            if covering:
                flag_uncertainty(covering[0], pending)
                covering[0]["source"]["uncertainty_from_predecessor"] = predecessor["item_id"]
            else:
                source["successor" if claim["treatment"] == "rename" else "merged_key"]["pending_from"] = pending


def consolidate(documents, portal_rows=(), *, observations=None, audit=None, reconciliation=None, successions=()):
    histories = defaultdict(list)
    aliases = {}
    pending_aliases = {}
    issues = []
    observations = observations if observations is not None else []
    audit = audit if audit is not None else []
    documents = sorted(documents, key=lambda record: notice_order(record["version"]))
    portal_index, unmatched = portal_evidence(documents, portal_rows)
    old_targets = defaultdict(list)
    events = []
    outcomes = {}
    for document in documents:
        issues.extend(dict(issue, series=SERIES) for issue in document["unplaced"])
        for entry in notice_entries(document):
            start, deferred, uncertain_dates, rule = effective_plan(document, entry)
            order = notice_order(document["version"])[1:]
            events.append((min(uncertain_dates, default=start), order, False, document, entry,
                           start, deferred, uncertain_dates, rule))
            if deferred:
                events.append((deferred[0]["effective"], order, True, document, entry,
                               start, deferred, uncertain_dates, rule))
            if entry["old_identity"]:
                old_targets[item_key(entry["old_identity"])].append((start, entry))
    for targets in old_targets.values():
        targets.sort(key=lambda pair: pair[0])

    deferred_operations = {}
    pending_by_item = defaultdict(dict)
    portal_aliases = {}
    for date, _, later, document, entry, start, deferred, uncertain_dates, rule in sorted(
            events, key=lambda event: event[:3]):
        version = document["version"]
        if later:
            identifier = outcomes[id(entry)]["item_id"]
            history = histories[identifier]
            operation = deferred_operations.get(id(entry))
            pending_by_item[identifier].pop(id(entry), None)
            event = {"effective": date, "clause": list(deferred[1])}
            outcomes[id(entry)]["deferred"] = event
            if operation is None:
                event["outcome"] = "unresolved"
                record_issue(issues, entry, "별도 시행 조항의 본문을 확정할 수 없음", item_id=identifier)
                continue
            source = operation["source"]
            event.update(text=operation["text"], source=source)
            tail = history[-1] if history else None
            if text := apply_deferred(operation, tail):
                revision = make_revision(identifier, {"제목": tail["title"], "path": tail["path"]},
                                         date, text, "변경", dict(source, item=tail["source"]["item"],
                                                                merged_from=tail["revision_id"],
                                                                merged_source=merged_source(tail)))
                if tail["valid_from"] == date:
                    history.pop()
                    record_issue(issues, tail, "같은 시행일 후속 개정으로 대체됨", item_id=identifier,
                                 revision_id=tail["revision_id"], replacement_source=revision["source"])
                else:
                    tail["valid_to"] = date
                revision["supersedes"] = history[-1]["revision_id"] if history else None
                history.append(revision)
                event.update(outcome="applied", revision_id=revision["revision_id"])
                outcomes[id(entry)]["deferred_revision_id"] = revision["revision_id"]
            else:
                reason = "후속 개정으로 별도 시행 조항의 통합 본문을 확정할 수 없음"
                observation = make_revision(identifier, entry, date, operation["text"], "변경",
                                            dict(source, partial=True, unresolved=[reason],
                                                 observation_kind="deferred_clause"))
                observations.append(observation)
                record_issue(issues, observation, reason, item_id=identifier,
                             revision_id=observation["revision_id"])
                event.update(outcome="clause_only", revision_id=observation["revision_id"])
                if tail:
                    flag_uncertainty(tail, date)
                    tail.setdefault("validity_warnings", []).append({
                        "kind": "unapplied_amendment", "effective": date, "source": source,
                    })
            continue
        old_identity = entry["old_identity"]
        new_key = item_key(entry)
        old_key = item_key(old_identity) if old_identity else new_key
        origin = aliases.get(old_key) or pending_aliases.get(old_key)
        if not origin and old_identity and (linked := prior_key(aliases, histories, old_key, entry)):
            old_key = linked
            origin = aliases[old_key]
        destination = aliases.get(new_key) or pending_aliases.get(new_key)
        identifier = origin or item_id(old_key)
        history = histories[identifier]
        previous = history[-1] if history else None
        action = entry["action"]
        default_rule = next((r for r in document.get("effective_rules", [])
                             if r["default"] and r["effective"] == start), None)
        basis = rule if rule and not deferred else default_rule
        source = dict(entry["source"], item=entry["항목"], notice_effective=version["시행일자"],
                      effective_basis=basis or "notice")
        reason = None
        if (origin and destination and origin != destination) or (
            old_key != new_key and destination and not origin
        ):
            reason = "개정 전후 항목 키가 서로 다른 이력과 충돌함"
        elif not origin and previous:
            reason = "이전 명칭이 재사용되어 항목을 구분할 수 없음"
        elif previous and ((action == "신설" and previous["status"] == "in_force")
                           or (action != "신설" and previous["status"] == "deleted")):
            reason = "개정 동작과 직전 기준의 상태가 충돌함"
        portal = portal_index[old_key] + (portal_index[new_key] if old_key != new_key else [])
        if old_identity and not previous and not reason:
            baseline = portal_baseline(portal, entry, date) if old_identity["path"] else None
            source["baseline_missing"] = baseline is None
            if baseline:
                before = dict(baseline["source"], item=old_identity["항목"],
                              successors=baseline["successors"], baseline_origin="hira",
                              earlier_history_unknown=True)
                previous = make_revision(identifier, old_identity, baseline["effective"],
                                         baseline["text"], "baseline", before)
            elif entry["old_text"]:
                before = dict(observed_source(entry), item=old_identity["항목"])
                unresolved = []
                if OMISSION.search(entry["old_text"]):
                    unresolved.append("현행 열의 생략 조항")
                if not old_identity["path"]:
                    before["identity_unknown"] = True
                    unresolved.append("현행 열의 구획 미확인")
                if unresolved:
                    before.update(partial=True, unresolved=unresolved)
                previous = make_revision(identifier, old_identity, None, entry["old_text"], "baseline", before)
        following = next((next_entry for next_date, next_entry in old_targets[new_key] if next_date > date), None)
        if uncertain_dates:
            reason = reason or "부칙의 별도 시행일을 항목에 연결할 수 없음"
        comparison, excluded = deferred_comparison(entry, previous, pending_by_item[identifier].values())
        text, evidence = (None, {}) if reason else complete_amendment(
            comparison, previous, portal, date, following, document.get("instructions", []))
        full_text = text
        if deferred and text is not None:
            text = split_effective_text(text, entry, previous, deferred)
            if text is None:
                reason = "별도 시행 조항의 시행 전 본문을 확정할 수 없음"
        if previous and not history:
            history.append(previous)
        if text is None:
            reason = reason or "개정 본문에 복원할 수 없는 생략 조항이 있음"
            status_date = None if uncertain_dates else date
            uncertain_from = date
            for affected in {identifier, destination} - {None}:
                if histories[affected]:
                    flag_uncertainty(histories[affected][-1], uncertain_from)
            if (reason == "개정 본문에 복원할 수 없는 생략 조항이 있음"
                    or uncertain_dates and not destination):
                pending_aliases[old_key] = pending_aliases[new_key] = identifier
            source.update(partial=True, unresolved=[reason], end_unknown=True,
                          observation_kind="unresolved_amendment")
            if not status_date:
                source.update(start_unknown=True, candidate_effective_dates=uncertain_dates)
            if previous:
                source["previous_verified_or_observed"] = previous["source"]
            observation = make_revision(identifier, entry, status_date, entry["new_text"], action, source)
            observations.append(observation)
            record_issue(issues, observation, reason, item_id=identifier, revision_id=observation["revision_id"])
            outcomes[id(entry)] = {"outcome": "unresolved", "item_id": identifier,
                                   "valid_from": status_date, "reason": reason}
            if deferred and not uncertain_dates:
                deferred_operations[id(entry)] = prepare_deferred(
                    deferred, full_text or entry["new_text"], None, source)
            continue
        obsolete = {key for key in (old_key, *pending_aliases)
                    if key != new_key and aliases.get(key) == identifier}
        for key in obsolete:
            del aliases[key]
        pending_aliases = {key: value for key, value in pending_aliases.items() if value != identifier}
        aliases[new_key] = identifier
        portal_aliases[old_key] = portal_aliases[new_key] = identifier
        if history:
            if previous["valid_from"] == date:
                displaced = history.pop()
                record_issue(issues, displaced, "같은 시행일 후속 개정으로 대체됨",
                             item_id=identifier, revision_id=displaced["revision_id"], replacement_source=source)
            else:
                previous["valid_to"] = date
        source.update(evidence)
        if excluded:
            source["deferred_comparison"] = excluded
        revision = make_revision(identifier, entry, date, text, action, source)
        if deferred:
            revision["source"]["deferred_clause"] = list(deferred[1])
            revision["source"]["deferred_until"] = deferred[0]["effective"]
            operation = prepare_deferred(deferred, full_text, revision, source)
            deferred_operations[id(entry)] = operation
            if operation:
                pending_by_item[identifier][id(entry)] = operation
        verify_applied(comparison, date, revision, full_text)
        revision["supersedes"] = history[-1]["revision_id"] if history else None
        history.append(revision)
        outcomes[id(entry)] = {"outcome": "applied", "item_id": identifier,
                               "revision_id": revision["revision_id"], "valid_from": date}
    for document in documents:
        version = document["version"]
        entries = document["entries"]
        date = version["시행일자"]
        audit.append({"sequence": version["행정규칙일련번호"], "notice_no": version["발령번호"],
                      "effective": date, "instructions": [
                          {"ordinal": inst["ordinal"], "attachment_ordinal": inst.get("attachment_ordinal"),
                           "target_entries": instruction_targets(inst, entries)}
                          for inst in document.get("instructions", [])],
                      "targets": [dict(outcomes[id(entry)], action=entry["action"],
                                       item=entry["항목"], title=entry["제목"], path=entry["path"],
                                       locator=entry["locator"]["comparison"],
                                       attachment_ordinal=entry["source"]["attachment_ordinal"])
                                  for entry in entries]})
    reconciled = reconcile_portal(histories, portal_aliases, portal_index, documents, observations)
    upgraded = {event["id"] for event in reconciled if event["outcome"] == "applied_portal"}
    candidates = [(dict(row, source=dict(row["source"], candidate_key=key)), "제목·분류 일치 후보")
                  for key, rows in portal_index.items() for row in rows
                  if row["source"]["evidence_grade"] == TITLE_CANDIDATE and row["id"] not in upgraded]
    add_portal_only(unmatched + candidates, observations)
    if reconciliation is not None:
        reconciliation.extend(reconciled)
    end_successions(histories, documents, successions)
    revisions = [revision for _, history in sorted(histories.items()) for revision in history]
    verify_revisions(revisions)
    return revisions, issues


def verify_applied(entry, date, revision, full_text):
    expected_status = "deleted" if entry["action"] == "삭제" else "in_force"
    if (revision["valid_from"] != date or revision["action"] != entry["action"] or revision["status"] != expected_status
            or revision["path"] != entry["path"] or revision["title"] != entry["제목"]
            or revision["source"]["item"] != entry["항목"]
            or (entry["action"] != "삭제" and align_omissions(entry["new_text"], full_text) is None
                and not (revision["source"].get("patch_method") == "operative_annex"
                         and operative_annex_matches(entry, full_text))
                and not (revision["source"].get("patch_method") in {"operative_instruction", "same_notice_portal"}
                         and annex_matches(entry["new_text"], full_text)))
            or entry["action"] == "삭제" and (entry["new_text"] or revision["text"])):
        raise ValueError("적용 개정의 시행일, 동작 또는 본문이 고시 근거와 일치하지 않습니다")


def verify_revisions(revisions):
    previous = {}
    seen = set()
    for revision in revisions:
        identifier = revision["item_id"]
        start, end = revision["valid_from"], revision["valid_to"]
        source = revision["source"]
        validate_credential_fields(revision)
        for date in (start, end):
            if date is not None and (not re.fullmatch(r"[0-9]{8}", date) or not hira_date(
                    (date[:4], date[4:6], date[6:]))):
                raise ValueError("개정 날짜 형식이 올바르지 않습니다")
        if not start and not source.get("start_unknown"):
            raise ValueError("시행일 미상 표시가 없습니다")
        if source.get("partial") and not source.get("unresolved"):
            raise ValueError("부분 본문의 미확인 근거가 없습니다")
        if revision["revision_id"] != revision_id(identifier, start, revision["text"]):
            raise ValueError("개정 ID 해시가 일치하지 않습니다")
        if revision["revision_id"] in seen or (start and end and start >= end):
            raise ValueError("개정 ID가 중복되었거나 유효기간이 올바르지 않습니다")
        seen.add(revision["revision_id"])
        if revision["status"] == "deleted" and revision["text"]:
            raise ValueError("삭제 개정의 본문이 비어 있지 않습니다")
        prior = previous.get(identifier)
        if prior and (start is None or prior["valid_to"] != start):
            raise ValueError("항목의 유효기간이 겹치거나 공백이 있습니다")
        if revision["supersedes"] != (prior["revision_id"] if prior else None):
            raise ValueError("개정 이력 연결이 끊겼습니다")
        previous[identifier] = revision
    if any(revision["valid_to"] is not None
           and revision["valid_to"] != revision["source"].get("successor", {}).get("effective")
           for revision in previous.values()):
        raise ValueError("마지막 개정이 후속 개정 없이 종료되었습니다")
