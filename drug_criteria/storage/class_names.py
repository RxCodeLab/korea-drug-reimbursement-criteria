import re

from drug_criteria.contracts.paths import DATA

CLASS_NAMES_PATH = DATA / "drug_class_names.json"


def resolve_class_headings(documents: list[dict], table_names: dict[str, str]) -> dict[str, str]:
    headings = {number: f"[{number}] {name}" for number, name in table_names.items()}
    notices = sorted(documents, key=lambda document: (
        document["version"].get("발령일자") or document["version"]["시행일자"],
        document["version"]["시행일자"],
        document["version"]["행정규칙일련번호"],
    ), reverse=True)
    notice_headings: dict[str, str] = {}
    for document in notices:
        for entry in document["entries"]:
            number = entry["class_no"]
            header = entry["class_header"]
            prefix = f"[{number}]"
            if re.fullmatch(r"[0-9]{3}", number) and header.startswith(prefix) and header[len(prefix):].strip():
                notice_headings.setdefault(number, header)
    headings.update(notice_headings)
    return headings
