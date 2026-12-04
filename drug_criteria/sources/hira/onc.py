import re

from drug_criteria.parsing.hira_dates import DATE, first_date
from drug_criteria.parsing.hira_onc_history import COMPILATION


def attachment_dates(entry, root):
    from drug_criteria.parsing.documents import ExtractionError, extract_document

    for file in entry["attachments"]:
        if file["role"] != "full" or file.get("format") not in {"hwp", "hwpx", "pdf"}:
            continue
        try:
            text = extract_document(root / file["file"], file["format"])
        except (OSError, ExtractionError):
            continue
        addenda = re.search(r"부\s*칙", text)
        section = text[addenda.end():] if addenda else text
        effective = sorted({
            value for match in re.finditer(
                rf"({DATE})\s*\.?\s*(?:부터\s*)?시행(?:한다|함)", section
            ) if (value := first_date(match[1]))
        })
        if effective:
            return {**entry, "effective_dates": effective, "date_locator": {"artifact": file["file"]}}
    return entry


def apply_history(entry, history):
    official = history.get(entry.get("notice_no"))
    if not official:
        return entry
    return {**entry, "issued": official["issued"],
            "board_effective_dates": entry.get("effective_dates", []),
            "effective_dates": official["effective_dates"],
            "date_locator": {"artifact": COMPILATION, "page": official["page"]}}
