import re

from drug_criteria.contracts.hira_records import sha256
from drug_criteria.contracts.text_normalization import normalize_punctuation
from drug_criteria.infra.checked_files import safe_url



def record(series, item_id, valid_from, title, path, text, source, action="baseline"):
    if not safe_url(source["url"]):
        raise ValueError("출처 주소에 인증 정보가 있거나 HTTPS가 아닙니다")
    source = {**source}
    if not valid_from:
        source["start_unknown"] = True
    text = normalize_punctuation(text).strip() if action != "삭제" else ""
    if not text and action != "삭제":
        raise ValueError("항목 본문이 비어 있습니다")
    revision_id = sha256(f"{item_id}|{valid_from}|{text}".encode())[:16]
    return {
        "series": series, "item_id": item_id, "revision_id": revision_id,
        "valid_from": valid_from, "valid_to": None,
        "status": "deleted" if action == "삭제" else "in_force", "action": action,
        "title": normalize_punctuation(title).strip(), "path": path, "text": text,
        "source": source, "supersedes": None,
    }


def notice_order(number):
    match = re.fullmatch(r"(\d+)-(\d+)", number or "")
    return tuple(map(int, match.groups())) if match else (0, 0)


def timeline(records, failures):
    grouped = {}
    for item in sorted(records, key=lambda entry: (
        entry["item_id"], entry["valid_from"] or "",
        entry["source"].get("issued") or entry["source"].get("posted") or "",
        notice_order(entry["source"]["notice_no"])
    )):
        dates = grouped.setdefault(item["item_id"], {})
        start = item["valid_from"]
        if start in dates:
            failures.append({"id": item["item_id"], "valid_from": start,
                             "superseded": dates[start], "winner": item["source"],
                             "reason": "동일 시행일의 앞선 개정본"})
        dates[start] = item
    output = []
    for dates in grouped.values():
        previous = None
        for item in map(dict.copy, dates.values()):
            if previous:
                if previous["valid_to"] is None or previous["valid_to"] > item["valid_from"]:
                    previous["valid_to"] = item["valid_from"]
                item["supersedes"] = previous["revision_id"]
            item["source"] = {**item["source"]}
            output.append(item)
            previous = item
    return output
