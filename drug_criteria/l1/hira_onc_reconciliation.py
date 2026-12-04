import re

from drug_criteria.parsing.hira_onc import comparison_identity
from drug_criteria.parsing.hira_onc import (
    CHAPTER,
    SERIAL_MARK,
    compact,
    disease_heading,
    section_name,
    table_disease,
)


def warn(item, event):
    item.setdefault("validity_warnings", []).append(event)
    source = item["source"]
    source["end_unknown"] = True
    source["unverified_from"] = min(source.get("unverified_from", event["effective"]), event["effective"])


def unresolved_coverage(scope, current):
    heading = scope.get("heading", "")
    family = scope.get("family") or disease_heading(heading)
    disease = scope.get("disease")
    if scope.get("affected_ids"):
        return {"kind": "direct_ids", "intersection_ids": sorted(set(scope["affected_ids"]) & current.keys())}
    if "일반원칙" in family:
        return {"kind": "general_principles", "chapter": CHAPTER[0]}
    families = scope.get("diseases") or ([family] if family else [])
    if families:
        coverage = {"kind": "tumor_family", "families": families}
        family_keys = [key for key, row in current.items()
                       if disease_heading(row["path"][len(CHAPTER)]) in families
                       and (not disease or table_disease(row) == disease)]
        sections = scope.get("section", scope.get("scope", []))
        keys = [key for key in family_keys
                if all(any(section_name(h) == section_name(section)
                           for h in current[key]["path"][len(CHAPTER) + 1:]) for section in sections)]
        if disease:
            coverage["disease"] = disease
        if families in (["g-csf주사제"], ["항구토제"]):
            return {**coverage, "kind": "supportive_care"}
        if scope.get("action") == "신설":
            return {**coverage, "kind": "prospective_addition"}
        regimen = scope.get("regimen")
        if regimen:
            identity = comparison_identity(SERIAL_MARK.sub("", regimen))
            matched = [key for key in keys if comparison_identity(current[key]["regimen"]) == identity]
            if not matched and sections:
                matched = [key for key in family_keys if comparison_identity(current[key]["regimen"]) == identity]
            if matched:
                return {**coverage, "kind": "candidate_ids", "candidate_ids": sorted(matched),
                        "intersection_ids": sorted(matched)}
        return {**coverage, "intersection_ids": sorted(keys or family_keys)}
    return {"kind": "chapter", "chapter": CHAPTER[1],
            "intersection_ids": sorted(current) if scope.get("action") != "신설" else []}


def attach_unresolved_scopes(scopes, notice_id, date, current, latest, applied_locations):
    for index, scope in enumerate(scopes, 1):
        coverage = unresolved_coverage(scope, current)
        intersecting = [key for key in coverage.pop("intersection_ids", [])
                        if scope["locator"] not in applied_locations.get(key, ())]
        scope_id = f"{notice_id}/{index}"
        scope.update(scope_id=scope_id, effective=date, coverage=coverage, intersecting_ids=intersecting)
        for key in intersecting:
            latest[key].setdefault("unresolved_scope_refs", []).append({"scope_id": scope_id, "effective": date})


def addresses_scope(draft, scope):
    if (draft.get("layout_only") or draft.get("note_withdrawals") or "previous_row" in draft["locator"]
            or not scope.get("fields") or not scope.get("regimen") or scope.get("action") != "변경"):
        return False
    published = dict(zip(map(compact, scope["headers"]), scope["fields"], strict=True))
    revised = dict(zip(map(compact, draft["headers"]), draft["fields"], strict=True))
    marked = {header for header, value in published.items()
              if re.search(r"<(?:변\s*경|추\s*가)>", value)}
    if (not marked or any("<삭제>" in compact(value) for value in published.values())
            or scope.get("notes") or scope.get("continuations")):
        return False
    return all(compact(re.sub(r"<(?:변\s*경|추\s*가)>", "", value)) == compact(revised.get(header, ""))
               for header, value in published.items() if header != "연번" and value)


def chapter_dependencies(scopes, source):
    general = [scope for scope in scopes if scope["coverage"]["kind"] == "general_principles"]
    if not general:
        return []
    dependency = {"chapter": CHAPTER[0], "effective": general[0]["effective"], "effective_to": None,
                  "scope_ids": [scope["scope_id"] for scope in general], "source": source}
    annex = "허가또는신고범위초과항암요법사용승인"
    if any(compact(scope["source_text"]).startswith("[별표]" + annex) for scope in general):
        dependency["applies_when"] = {"use": "off_label",
                                     "activities": ["approval_request", "reporting"]}
    return [dependency]


def published_item_deficits(scopes, notice_id, expected, effective):
    item_locator = expected["변경"]["locators"].get("items")
    if item_locator is None:
        return []

    confirmed = {
        "45652": ("general_principles", "supportive_care"),
        "45653": ("tumor_family",),
        "45658": ("supportive_care",),
        "45659": ("general_principles",),
        "45660": ("tumor_family", "supportive_care"),
    }.get(notice_id, ())
    deficit = []
    for kind in confirmed:
        refs = [scope["scope_id"] for scope in scopes
                if scope.get("action") == "변경" and scope["coverage"]["kind"] == kind]
        if refs:
            deficit.append({"action": "변경", "count": 1, "unit": "items", "effective": effective,
                            "locator": item_locator, "scope_ids": refs})
    return deficit
