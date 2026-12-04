import re
from collections import Counter

from drug_criteria.contracts.hira_records import sha256
from drug_criteria.parsing.hira_onc import (
    comparison_identity,
    CHAPTER,
    DELETE_MARK,
    INSTITUTION_CLAUSE,
    NOTE_DELETE,
    PARTIAL,
    compact,
    disease_heading,
    header_columns,
    regimen_identity,
    row_key,
    row_labels,
    section_name,
    table_disease,
)


def scoped_rows(change, current):
    return [item for item in current.values()
            if disease_heading(item["path"][len(CHAPTER)]) == change["family"]
            and list(map(compact, item["headers"])) == change["headers"]
            and all(any(section_name(heading) == section_name(h) for h in item["path"][len(CHAPTER) + 1:])
                    for heading in change["scope"])]


def amendment_target(change, current):
    if "prior_row" in change:
        old = change["prior_row"]
        matches = [item for item in current.values()
                   if disease_heading(item["path"][len(CHAPTER)]) == change["family"]
                   and list(map(compact, item["headers"])) == old["headers"]
                   and item["serial"] == old["serial"]
                   and comparison_identity(item["regimen"]) == comparison_identity(old["regimen"])]
        return matches[0] if len(matches) == 1 else None
    matches = scoped_rows(change, current)
    existing = [item for item in matches if item["serial"] == change["serial"]]
    if change["action"] == "신설":
        paths = {tuple(item["path"]): item for item in matches}
        return next(iter(paths.values())) if not existing and len(paths) == 1 else None
    if not change["scope"] and len({tuple(item["path"]) for item in matches}) > 1:
        return None

    prior_regimen = re.sub(r"주\s*\d+\s*<삭\s*제>\s*,?\s*|\(IV\)\s*<변\s*경>", "", change["regimen"])
    deleting = change["action"] == "삭제"
    identity_func = comparison_identity if deleting else regimen_identity
    identity = identity_func(DELETE_MARK.sub("", prior_regimen) if deleting else prior_regimen)
    disease = table_disease(change)

    candidates = matches if "주요암종" in change["headers"] else existing
    matching = [item for item in candidates if identity_func(item["regimen"]) == identity
                and table_disease(item) == disease]
    if len(matching) > 1 and "급여요법" in change["headers"]:
        col = change["headers"].index("급여요법")
        printed = comparison_identity(DELETE_MARK.sub("", change["fields"][col]))
        matching = [row for row in matching if printed and comparison_identity(row["fields"][col]) == printed]
    return matching[0] if identity and len(matching) == 1 else None




def apply_change(change, current, reserved=()):
    draft = {**change}
    fields = list(change["fields"])
    notes = list(change["notes"])
    anchor = amendment_target(change, current)
    col = header_columns(change["headers"])
    if change["action"] == "변경":
        if (anchor and anchor.get("continuations") and not change.get("continuations")
                and any(compact(tail) not in compact(field)
                        for section in anchor["continuations"]
                        for field, tail in zip(fields, section["fields"], strict=True))):
            return None
        removed = set(re.findall(r"주\s*(\d+)\s*<삭\s*제>", fields[col]))
        explicit_removals = {note["label"] for note in notes if re.search(r"<삭\s*제>$", note["text"].rstrip())}
        if removed != explicit_removals:
            return None
        fields[col] = re.sub(r"주\s*\d+\s*<삭\s*제>\s*,?\s*", "", fields[col])
        fields[col] = re.sub(r"(\(IV\))\s*<변\s*경>", r"\1", fields[col])
        if "투여대상" in change["headers"]:
            target_col = change["headers"].index("투여대상")
            fields[target_col] = re.sub(r"[ \t]*<추\s*가>", "", fields[target_col]).rstrip()
        if "주요암종" in change["headers"]:
            permit, remarks = change["headers"].index("허가사항"), change["headers"].index("비고")
            fields[permit] = re.sub(r"^[^\n]+\(비급여\)\s*<삭\s*제>\s*\n+", "", fields[permit])
            fields[remarks] = re.sub(r"\s*<추\s*가>$", "", fields[remarks])
        notes = [note for note in notes if note["label"] not in removed]
        if anchor and change.get("scoped_pdf_note"):

            labels_in_pdf = {note["label"] for note in notes}
            notes.extend({**note, "locator": {"artifact": anchor["locator"]["artifact"], **note["locator"]}}
                         for note in anchor["notes"] if note["label"] not in labels_in_pdf)
    if anchor is None and change["action"] == "신설" and "주요암종" in change["headers"]:
        rows = scoped_rows(change, current)
        disease = table_disease(change)
        if (disease and len({tuple(row["path"]) for row in rows}) == 1
                and not any(table_disease(row) == disease
                            and regimen_identity(row["regimen"]) == regimen_identity(change["regimen"])
                            and (not change.get("renumbered_addition")
                                 or list(map(compact, row["fields"][col + 1:]))
                                 == list(map(compact, fields[col + 1:])))
                            for row in rows)):
            anchor = rows[0]
            draft["serial"] += "-" + sha256(f"{disease}|{regimen_identity(change['regimen'])}".encode())[:10]
    if anchor is None and change["action"] == "신설" and change["scope"]:

        parents = {tuple(row["path"][:len(CHAPTER) + 1]) for row in current.values()
                   if disease_heading(row["path"][len(CHAPTER)]) == change["family"]}
        siblings = [row for row in current.values() if disease_heading(row["path"][len(CHAPTER)]) == change["family"]
                    and row["headers"] == change["headers"] and len(row["path"]) > len(CHAPTER) + 1
                    and section_name(row["path"][len(CHAPTER) + 1]) == section_name(change["scope"][0])]
        path = [*next(iter(parents)), *change["scope"]] if len(parents) == 1 else []
        same_path = any(row["path"] == path and row["serial"] == change["serial"] for row in current.values())
        new_path = path and not any(row["path"] == path for row in siblings)
        if siblings and new_path and not same_path:
            anchor = {"path": path, "tumor": siblings[0]["tumor"], "stage_heading": change["scope"][-1]}
    if anchor and change["action"] == "삭제":
        removed = set(NOTE_DELETE.findall(fields[col]))
        if removed:
            prior_notes = {note["label"]: note for note in anchor["notes"]}
            printed_notes = {note["label"]: note for note in notes if DELETE_MARK.search(note["text"])}
            if (removed != printed_notes.keys() or not removed <= prior_notes.keys()
                    or not removed <= row_labels(anchor["fields"])
                    or any(value and compact(value) != compact(prior)
                           for index, (value, prior) in enumerate(zip(fields, anchor["fields"], strict=True))
                           if index not in {0, col})
                    or any(compact(DELETE_MARK.sub("", printed_notes[label]["text"]))
                           != compact(prior_notes[label]["text"]) for label in removed)):
                return None
            pattern = re.compile(r"주\s*(?:" + "|".join(sorted(removed)) + r")(?!\d|\s*(?:회|일|차|주기|개월))")
            new_fields = [pattern.sub("", field) for field in anchor["fields"]]
            return {**anchor, "action": "변경", "locator": {**change["locator"], "previous_row": anchor["locator"]},
                    "fields": new_fields, "regimen": new_fields[col],
                    "notes": [note for note in anchor["notes"] if note["label"] not in removed],
                    "note_withdrawals": [printed_notes[label] for label in sorted(removed)]}

        if not change.get("prior_row") and not (
            all(not field or field == "-" for field in fields[2:])
            or all(not field or field == "-" or DELETE_MARK.search(field) for field in fields[1:])
            or ("주요암종" in change["headers"] and all(
                DELETE_MARK.search(fields[change["headers"].index(header)])
                for header in ("항암제병용요법", "급여요법", "급여기준")
            ))
        ):
            return None
        return {**anchor, "action": "삭제", "locator": change["locator"],
                "withdrawn_fields": dict(zip(change["headers"], fields, strict=True))}
    all_fields = [*fields, *(field for entry in change.get("continuations", []) for field in entry["fields"])]
    if anchor is None or any(PARTIAL.search(field) for field in all_fields):
        return None
    if change["action"] != "삭제" and "투여대상" in change["headers"] and not fields[change["headers"].index("투여대상")]:
        return None
    if change["action"] != "신설":
        draft["serial"] = anchor["serial"]
    draft.update(tumor=anchor["tumor"], path=anchor["path"],
                 stage_heading=change.get("stage_heading", anchor.get("stage_heading")),
                 fields=fields, regimen=fields[col])
    if change["action"] == "신설" and row_key(draft["tumor"], draft["path"], draft["serial"]) in reserved:

        identity = f"{table_disease(change)}|{regimen_identity(draft['regimen'])}"
        draft["serial"] += "-" + sha256(identity.encode())[:10]
        if row_key(draft["tumor"], draft["path"], draft["serial"]) in reserved:
            return None
    referenced = row_labels(all_fields)
    notes = [note for note in notes if note["label"] in referenced]
    counts = Counter(note["label"] for note in notes)
    if change["action"] != "삭제" and (
        set(counts) != referenced or any(count > 1 for count in counts.values())
        or any(PARTIAL.search(note["text"]) for note in notes)
    ):
        return None
    draft["notes"] = notes
    draft["headers"] = change["headers"] if "prior_row" in change else anchor.get("headers", change["headers"])
    return draft


def apply_institution_change(change, current):
    outputs = {}
    pending = []
    for key, row in current.items():
        family = disease_heading(row["path"][len(CHAPTER)])
        detailed = f"{family}({table_disease(row)})"
        if family not in change["diseases"] and detailed not in change["diseases"]:
            continue
        candidates = [note for note in row.get("notes", [])
                      if "면역관문억제제(" in compact(note["text"])]
        if not candidates:
            continue
        if len(candidates) != 1 or not INSTITUTION_CLAUSE.search(candidates[0]["text"]):
            pending.append(key)
            continue
        old = candidates[0]
        updated = INSTITUTION_CLAUSE.sub(lambda _: change["institution_clause"] + "\n", old["text"], count=1)
        outputs[key] = {**row, "locator": {**change["locator"], "previous_row": row["locator"]},
                        "notes": [{**note, "text": updated, "locator": {**change["locator"],
                                  "previous_note": old["locator"]}} if note is old else note
                                  for note in row["notes"]], "action": "변경"}
    return outputs, pending
