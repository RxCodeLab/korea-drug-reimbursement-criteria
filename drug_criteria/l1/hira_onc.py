import re
from collections import Counter, defaultdict

from drug_criteria.l1.hira_onc_changes import amendment_target, apply_change, apply_institution_change
from drug_criteria.l1.hira_onc_reconciliation import (
    addresses_scope,
    attach_unresolved_scopes,
    chapter_dependencies,
    published_item_deficits,
    warn,
)
from drug_criteria.contracts.hira_records import date_provenance
from drug_criteria.l1.hira_records import notice_order, record, timeline
from drug_criteria.parsing.documents import ExtractionError
from drug_criteria.parsing.hira_onc import (
    DELETE_MARK,
    FORMAT_ORDER,
    NOTE_DELETE,
    compact,
    notice_evidence,
    proposal_payloads,
    read_attachment,
    reclassified_regimens,
    regimen_identity,
    regimen_name,
    row_key,
    row_text,
    structured_changes,
    supplement_myeloma_notes,
    table_disease,
)
from drug_criteria.parsing.hira_onc_history import COMPILATION
from drug_criteria.parsing.hira_onc_pdf import pdf_baseline
from drug_criteria.storage.l1 import read_json, write_jsonl


SERIES = "hira_onc"


def render_record(draft, source, effective, action="baseline"):
    text = row_text(draft["headers"], draft["fields"])
    for section in draft.get("continuations", []):
        text += "\n" + row_text(draft["headers"], section["fields"])
    if draft.get("stage_heading"):
        text += "\n" + draft["stage_heading"]
    if draft.get("notes"):
        text += "\n" + "\n".join(note["text"] for note in draft["notes"])
    source = {**source}
    unresolved = []
    if draft.get("unresolved"):
        unresolved.append({"footnotes": draft["unresolved"]})
    if any(re.search(r"생\s*략|현행과\s*같음", field) for field in draft["fields"]):
        unresolved.append({"reason": "원문 표에 생략 표시"})
    if unresolved:
        source.update(partial=True, unresolved=unresolved)
    result = record(SERIES, row_key(draft["tumor"], draft["path"], draft["serial"]), effective,
                    regimen_name(draft["regimen"]), draft["path"], text,
                    {**source, "locator": draft["locator"]}, action)
    result["verified_current"] = False
    if action == "삭제":
        result["withdrawn_fields"] = draft["withdrawn_fields"]
    else:
        result["table_fields"] = dict(zip(draft["headers"], draft["fields"], strict=True))
        result["footnotes"] = draft.get("notes", [])
    if draft.get("layout_only"):
        result["source"]["locator"] = {**result["source"]["locator"], "layout_only": True}
    if draft.get("unresolved"):
        result["unresolved_footnotes"] = draft["unresolved"]
    return result


def run(raw_dir, output_dir):
    drafts, failures, source, effective = pdf_baseline(raw_dir / COMPILATION)
    items = [render_record(draft, source, effective) for draft in drafts]
    latest = {item["item_id"]: item for item in items}
    current = {row_key(draft["tumor"], draft["path"], draft["serial"]): draft for draft in drafts}
    fetched = {entry["id"]: entry for entry in read_json(raw_dir / "onc.json")}
    listing = read_json(raw_dir / "listings.json")["onc"]
    subsequent, reconciliation = [], []
    scopes_by_id = {}
    for entry in listing:
        if entry["posted"] and entry["posted"] < source["issued"]:
            continue
        if entry["notice_no"] == source["notice_no"]:
            continue
        detail = fetched.get(entry["id"])
        if detail is None or detail.get("error"):
            failures.append({"id": entry["id"], "url": entry["url"], "reason": "공고 상세 또는 첨부 수집 미완료"})
            continue
        dates = detail["effective_dates"]
        if len(dates) != 1 or dates[0] <= effective:
            failures.append({"id": entry["id"], "url": entry["url"], "dates": dates,
                             "reason": "개정 시행일을 하나로 확정하거나 기준본 이후로 배치할 수 없음"})
            continue
        issued, expected, evidence = notice_evidence(raw_dir, detail)
        subsequent.append((dates[0], detail, issued, expected, evidence))
    for valid_from, notice, issued, expected, evidence in sorted(subsequent, key=lambda row: (
        row[0], row[2] or row[1]["posted"] or "", notice_order(row[1]["notice_no"])
    )):
        choices = sorted(notice["attachments"], key=lambda file: (
            file["role"] != "full", FORMAT_ORDER.get(file.get("format"), 2), int(file["ordinal"])
        ))
        failure_base = {"id": notice["id"], "notice_no": notice["notice_no"], "url": notice["url"]}
        proposals, selected_errors, earlier_errors, renditions = [], [], [], []
        selected = None
        for file in choices:
            artifact = file.get("file")
            if selected or file.get("format") not in FORMAT_ORDER:
                same_label = (selected and file["role"] == selected["role"] and file["name"] == selected["name"])
                rendition = {"artifact": artifact, "url": file["url"], "kind": "source_range",
                             "reason": "구조화 적용에서 제외한 첨부 전체"}
                if same_label:
                    rendition["rendition_of"] = selected["file"]
                    if file.get("format") in FORMAT_ORDER:
                        try:
                            alternate, errors = structured_changes(read_attachment(raw_dir, file), artifact)
                            failures.extend({**failure_base, **error} for error in errors)
                            rendition["structured_equivalent"] = proposal_payloads(alternate) == proposal_payloads(proposals)
                        except (ExtractionError, KeyError, IndexError, OSError, ValueError):
                            rendition["structured_equivalent"] = None
                renditions.append(rendition)
                continue
            try:
                tables = read_attachment(raw_dir, file)
                proposals, errors = structured_changes(tables, artifact)
            except (ExtractionError, KeyError, IndexError, OSError, ValueError) as exc:
                errors = [{"reason": f"첨부 구조 추출 실패: {exc}", "artifact": artifact}]
            failures.extend({**failure_base, **error} for error in errors)
            if proposals:
                selected = file
                selected_errors = errors
            else:
                earlier_errors.extend(errors)
        failures.extend({**failure_base, **entry} for entry in renditions)
        if not proposals:
            selected_errors = earlier_errors
            failures.append({**failure_base, "reason": "개정 첨부에서 적용할 수 있는 구조화 행 없음"})

        source = {"publisher": "건강보험심사평가원", "notice_no": notice["notice_no"],
                  **date_provenance(issued, notice["posted"]), "url": notice["url"],
                  **evidence, "attachment_sha256": selected["sha256"] if selected else None}
        structured = dict(Counter(proposal["action"] for proposal in proposals))
        if notice["id"] == "45649" and selected and selected["role"] == "full":
            proposals = reclassified_regimens(tables, proposals, selected["file"])
        if notice["id"] in {"45649", "45650", "45662"} and selected and selected["role"] == "full":
            for proposal in proposals:
                if proposal["action"] == "신설" and "주요암종" in proposal["headers"]:
                    proposal["renumbered_addition"] = True
                    disease_col = proposal["headers"].index("주요암종")
                    if (notice["id"] == "45649" and not proposal["fields"][disease_col]
                            and "inavolisib" in compact(proposal["regimen"])
                            and (where := expected["신설"]["locators"].get("regimens"))):
                        proposal["fields"][disease_col] = "유방암"
                        proposal["locator"]["disease_locator"] = where
        supplement_myeloma_notes(raw_dir, notice, proposals)
        applied, missed, pending = defaultdict(list), Counter(), defaultdict(list)
        applied_units, applied_locations = defaultdict(set), defaultdict(list)
        unresolved_scope, direct_scopes, note_withdrawals, missed_notes = [], [], [], []

        def apply(key, draft):
            item = render_record(draft, source, valid_from, draft["action"])
            action = draft["action"]
            previous = latest.get(key, {})
            if action == "변경":
                inherited = [ref for ref in previous.get("unresolved_scope_refs", [])
                             if not addresses_scope(draft, scopes_by_id[ref["scope_id"]])]
                if inherited:
                    item["unresolved_scope_refs"] = inherited
            note_deletions = draft.get("note_withdrawals")
            if note_deletions:
                note_withdrawals.append({"published_action": "삭제", "item_id": key,
                                         "revision_id": item["revision_id"], "notes": note_deletions})
            if draft["action"] == "삭제":
                current.pop(key)
            else:
                current[key] = {name: value for name, value in draft.items()
                                if name not in {"layout_only", "note_withdrawals"}}
            latest[key] = item
            items.append(item)
            applied[action].append(key)
            applied_locations[key].append(draft["locator"])
            if draft.get("layout_only") or note_deletions:
                return
            disease = table_disease(draft)
            identity = regimen_identity(draft["regimen"])
            if notice["id"] == "45658" and action == "신설":

                applied_units[action].update((key, part) for part in range(1 + len(draft.get("continuations", []))))
            elif "주요암종" in map(compact, draft["headers"]):
                applied_units[action].add((disease, identity))
            elif notice["id"] == "45656" and action == "변경":

                applied_units[action].add((draft["tumor"], identity))
            else:
                applied_units[action].add(key)

        for proposal in proposals:
            action = proposal["action"]
            if "institution_clause" in proposal:
                changed, ambiguous = apply_institution_change(proposal, current)
                for key, draft in changed.items():
                    apply(key, draft)
                required = expected.get(action, {}).get("regimens")
                missing = max(0, required - len(changed)) if required is not None else None
                if missing != 0 or ambiguous:
                    scope = {"locator": proposal["locator"], "action": action, "diseases": proposal["diseases"],
                             "expected": required, "applied": sorted(changed), "unmatched": missing,
                             "reason": "급여인정기관 개정 적용 대상 수 불일치"}
                    failures.append({**failure_base, **scope})
                    if missing != 0:
                        unresolved_scope.append(scope)
                    missed[action] += missing or len(ambiguous)
                for key in ambiguous:
                    pending[key].append(proposal["locator"])
                continue
            draft = apply_change(proposal, current, latest)
            if draft is None:
                target = amendment_target(proposal, current)
                key = row_key(target["tumor"], target["path"], target["serial"]) if target and action != "신설" else None
                scope = {"locator": proposal["locator"], "action": action, "heading": proposal["heading"],
                         "family": proposal["family"], "fields": proposal["fields"], "headers": proposal["headers"],
                         "notes": proposal["notes"], "continuations": proposal.get("continuations", []),
                         "disease": table_disease(proposal), "section": proposal["scope"],
                         "serial": proposal["serial"], "regimen": proposal["regimen"]}
                if key:
                    scope["affected_ids"] = [key]
                failures.append({**failure_base, **scope,
                                 "reason": "원문 행의 대상 또는 전체 개정 문구를 확정할 수 없음"})
                missed[action] += 1 + len(proposal.get("continuations", []))
                if action == "삭제" and (removed := set(NOTE_DELETE.findall(proposal["regimen"]))):
                    missed_notes.extend(note for note in proposal["notes"]
                                        if note["label"] in removed and DELETE_MARK.search(note["text"]))
                if key:
                    pending[key].append(proposal["locator"])
                    direct_scopes.append(scope)
                else:
                    unresolved_scope.append(scope)
                continue
            apply(row_key(draft["tumor"], draft["path"], draft["serial"]), draft)

        structural_edits = [error for error in selected_errors
                            if error.get("kind") in {"structural_edit", "omission_marker"}]
        unresolved_scope.extend(error for error in selected_errors if error not in structural_edits
                                and (error.get("action") or (not proposals and error.get("kind") != "source_range")))
        unresolved_scope.extend(direct_scopes)
        attach_unresolved_scopes(unresolved_scope, notice["id"], valid_from, current, latest, applied_locations)
        scopes_by_id.update((scope["scope_id"], scope) for scope in unresolved_scope)
        for key, locations in pending.items():
            if key not in current:
                continue
            warn(latest[key], {"kind": "unapplied_amendment", "effective": valid_from, "source": {
                **source, "locator": locations[0], "related_locators": locations[1:],
            }})
        published_delta = {action: (None if values["regimens"] is None
                                    else values["regimens"] - len(applied_units[action]))
                           for action, values in expected.items()}
        deletion_deficit = published_delta["삭제"]
        published_unapplied = published_item_deficits(unresolved_scope, notice["id"], expected, valid_from)
        if deletion_deficit is not None and deletion_deficit > 0:
            published_unapplied.append({"action": "삭제", "count": deletion_deficit, "unit": "regimens",
                                        "effective": valid_from, "locator": expected["삭제"]["locators"]["regimens"]})
        if missed_notes:
            published_unapplied.append({"action": "삭제", "count": len(missed_notes), "unit": "notes",
                                        "effective": valid_from, "locator": missed_notes[0]["locator"],
                                        "notes": missed_notes})
        if (expected["삭제"]["regimens"] is None and expected["삭제"]["items"] == 1
                and not applied.get("삭제") and not note_withdrawals):
            published_unapplied.append({"action": "삭제", "count": 1, "unit": "items",
                                        "effective": valid_from, "locator": expected["삭제"]["locators"]["items"]})
        reconciliation.append({**failure_base, "valid_from": valid_from, **evidence,
                               "published_minus_applied": published_delta,
                               "published_unapplied": published_unapplied,
                               "expected": expected, "structured": structured,
                               "applied_ids": dict(applied), "applied_regimens": {action: len(keys) for action, keys in applied_units.items()},
                               "applied_note_withdrawals": note_withdrawals, "structural_edits": structural_edits,
                               "chapter_dependencies": chapter_dependencies(unresolved_scope, source),
                               "unplaced_structured": dict(missed), "unresolved_notice_scope": unresolved_scope,
                               **({"unresolved_notice_source": source} if unresolved_scope else {}),
                               "affected_unresolved_ids": sorted(pending),
                               "unparsed_ranges": sum(error.get("kind") != "source_range" for error in selected_errors)})

    output = timeline(items, failures)
    for item in output:
        item["verified_current"] = (item["valid_to"] is None and item["status"] == "in_force"
                                    and not item["source"].get("partial") and not item["source"].get("end_unknown")
                                    and not item.get("unresolved_scope_refs"))
    write_jsonl(output_dir / f"{SERIES}.jsonl", output, compact=True)
    write_jsonl(output_dir / f"{SERIES}.unplaced.jsonl", failures, compact=True)
    write_jsonl(output_dir / f"{SERIES}.reconciliation.jsonl", reconciliation, compact=True)
    print(f"항암요법 L1 {len(output)}건, 미배치 {len(failures)}건")
