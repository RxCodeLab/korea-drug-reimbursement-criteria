import hashlib
import re
from datetime import date, timedelta


OUTSIDE_ROWS = frozenset({"general_principles", "supportive_care"})
MARK = re.compile(r"<\s*(?:신\s*설|변\s*경|추\s*가|삭\s*제)\s*>")
UNCOVERED = re.compile(r"\(\s*비\s*급\s*여\s*\)")
BASELINE_NOTICE = "2025-210"
REVIEWED_NOTES = {
    "45653/4": {
        "evidence": {"artifact": "onc/attachments/45653-1.bin", "page": 11},
        "outside": ("Ⅰ/15/5", "Ⅰ/15/6", "Ⅰ/15/7", "Ⅰ/15/12", "Ⅰ/15/13", "Ⅰ/15/14"),
    },
}
DISEASE = re.compile(r"대상질환:\s*([^\n]*)")
ADDED = re.compile(r"<\s*추\s*가\s*>")
SUBROW = re.compile(r"\s*([가-하])\.")


def compact(text):
    return re.sub(r"\s+", "", text).casefold()


def scope_rows(scope, texts):
    kind = (scope.get("coverage") or {}).get("kind")
    if kind in OUTSIDE_ROWS:
        return "outside_rows", ()
    if kind == "prospective_addition" and scope.get("action") == "신설":
        if "대상질환" in (scope.get("headers") or ()) and (
                not re.match(r"\s*(\d+)\.", scope.get("heading") or "") or not scope.get("disease")):
            return None
        return "addition", ()
    if subrow_addition(scope, texts):
        return "addition", ()
    if kind == "direct_ids":
        rows = tuple(sorted(scope.get("affected_ids") or ()))
        return ("rows", rows) if rows and all(row in texts for row in rows) else None
    if kind != "tumor_family":
        return None
    candidates = [row for row in scope.get("intersecting_ids") or () if row in texts]
    if not candidates:
        return None
    if scope.get("regimen"):
        name = re.split(r"[∙▪]\s*투여", scope["regimen"], maxsplit=1)[0]
        drugs = [part for part in (compact(UNCOVERED.sub("", MARK.sub("", piece))) for piece in re.split(r"[+±→]", name))
                 if part]
        hits = tuple(row for row in candidates if all(drug in compact(texts[row]) for drug in drugs))
        return ("rows", hits) if drugs and len(hits) == 1 else None
    reviewed = REVIEWED_NOTES.get(scope.get("scope_id"))
    if reviewed is None or not set(reviewed["outside"]) <= set(candidates):
        return None
    hits = tuple(sorted(row for row in candidates if row not in reviewed["outside"]))
    return ("rows", hits) if hits else ("outside_rows", ())


def subrow_addition(scope, texts):
    rows = scope.get("affected_ids") or ()
    fields = scope.get("fields") or ()
    if (scope.get("action") != "변경" or (scope.get("coverage") or {}).get("kind") != "direct_ids"
            or len(rows) != 1 or rows[0] not in texts or len(fields) < 3):
        return False
    label = SUBROW.match(fields[2])
    present = {match.group(1) for match in re.finditer(r"(?m)^(?:[^:\n]+:\s*)?([가-하])\.", texts[rows[0]])}
    return bool(label) and label.group(1) not in present and all(ADDED.search(field) for field in fields[2:])


def scope_key(scope, texts):
    if (scope.get("coverage") or {}).get("kind") == "prospective_addition" and scope.get("action") == "신설" \
            or subrow_addition(scope, texts):
        try:
            return "addition", addition_key(scope, texts)[0]
        except ValueError:
            pass
    locator = scope.get("locator") or {}
    return (scope.get("action"), scope.get("serial"), compact(scope.get("regimen") or ""),
            compact("\n".join(scope.get("fields") or ())), locator.get("artifact"), locator.get("table"),
            locator.get("outer_row"), locator.get("child"), locator.get("row"))


def notice_resolution(record, texts):
    resolved = {}
    keys = set()
    for scope in record.get("unresolved_notice_scope") or ():
        if scope["scope_id"] in resolved:
            raise ValueError(f"항암 공고 대사 기록의 범위 ID가 중복됩니다 ({scope['scope_id']})")
        key = scope_key(scope, texts)
        if key in keys:
            raise ValueError(f"항암 공고 대사 기록에 같은 요법 범위가 두 번 있습니다 ({scope['scope_id']})")
        keys.add(key)
        resolved[scope["scope_id"]] = scope_rows(scope, texts)
    unapplied = all(entry.get("scope_ids") and all(resolved.get(scope_id) for scope_id in entry["scope_ids"])
                    for entry in record.get("published_unapplied") or ())
    actions = {}
    for scope in record.get("unresolved_notice_scope") or ():
        actions[scope.get("action")] = actions.get(scope.get("action"), 0) + 1
    counted = all(actions.get(action, 0) >= count for action, count in (record.get("published_minus_applied") or {}).items()
                  if isinstance(count, int))
    return unapplied and counted and all(resolved.values()), resolved


def resolutions(records, texts):
    by_scope, open_notices = {}, []
    for record in records:
        complete, resolved = notice_resolution(record, texts)
        by_scope.update(resolved)
        if not complete:
            open_notices.append(record)
    return by_scope, open_notices


def resolved_ref(ref, by_scope):
    return by_scope.get(ref["scope_id"]) is not None


def previous_day(value):
    day = date(int(value[:4]), int(value[4:6]), int(value[6:])) - timedelta(days=1)
    return day.strftime("%Y%m%d")


def scope_drugs(scope):
    name = re.split(r"[∙▪\uf09f•·]?\s*투여", scope.get("regimen") or "", maxsplit=1)[0]
    return [part for part in (compact(UNCOVERED.sub("", MARK.sub("", piece))) for piece in re.split(r"[+±→]", name))
            if part]


def item_caps(records, by_scope, texts, item_parts=lambda item, text: ()):
    caps = {}
    for record in records:
        for scope in record.get("unresolved_notice_scope") or ():
            found = by_scope.get(scope["scope_id"])
            if found and found[0] == "rows":
                last = previous_day(scope.get("effective") or record["valid_from"])
                drugs = scope_drugs(scope)
                for row in found[1]:
                    parts = item_parts(row, texts.get(row, ""))
                    keys = [key for key, head, _ in parts if drugs and all(drug in compact(head) for drug in drugs)]
                    for key in keys or [key for key, _, _ in parts] or [row]:
                        caps[key] = min(caps.get(key, last), last)
    return caps


def addition_key(scope, texts):
    if subrow_addition(scope, texts):
        row, = scope["affected_ids"]
        label = SUBROW.match(scope["fields"][2]).group(1)
        digest = hashlib.sha256(compact("\n".join(scope["fields"][2:])).encode()).hexdigest()[:10]
        return f"{row}+{label}{digest}", row
    section = re.match(r"\s*(\d+)\.", scope.get("heading") or "")
    name = addition_name(scope.get("regimen") or "")
    if not section or not name or not scope.get("serial"):
        raise ValueError(f"항암 공고 신설 요법을 읽지 못했습니다 ({scope['scope_id']})")
    prefix = f"Ⅰ/{section.group(1)}/"
    digest = hashlib.sha256(compact(name).encode()).hexdigest()[:10]
    return f"{prefix}{scope['serial']}+{digest}", min((row for row in texts if row.startswith(prefix)), default=None)


def additions(records, texts):
    found = {}
    for record in records:
        for scope in record.get("unresolved_notice_scope") or ():
            if ((scope.get("coverage") or {}).get("kind") != "prospective_addition" or scope.get("action") != "신설") \
                    and not subrow_addition(scope, texts):
                continue
            key, sibling = addition_key(scope, texts)
            name = addition_name(scope.get("regimen") or "")
            if key in found:
                raise ValueError(f"항암 공고 신설 요법의 식별자가 겹칩니다 ({key})")
            found[key] = {
                "scope_id": scope["scope_id"], "notice_id": record["id"], "notice_no": record.get("notice_no"),
                "effective": scope.get("effective") or record["valid_from"], "locator": scope["locator"],
                "title": name, "text": "\n".join(scope.get("fields") or ()), "sibling": sibling,
            }
    return found


def addition_name(regimen):
    first = re.split(r"\s*[∙▪\uf09f•·]?\s*투여\s*(?:대상|단계|요법)\s*:", regimen, maxsplit=1)[0].split("※")[0]
    lines = [line.strip() for line in MARK.sub("", first).split("\n") if line.strip()]
    kept = lines[:1] + [line for line in lines[1:] if line[0] in "+±→"]
    return re.sub(r"\s+", " ", " ".join(kept)).strip()
