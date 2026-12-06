from pathlib import Path

from drug_criteria.contracts.public_paths import annex_page_path
from drug_criteria.site.criterion import criteria_page
from drug_criteria.site.metadata import FOOTER_LABEL_PLACEHOLDER


def write_annex_pages(documents: list[dict], footer_label: str, *, public: Path, coverage: bool = False) -> set[str]:
    paths = set()
    for document in documents:
        version = document["version"]
        for entry in document["entries"]:
            if entry["class_no"] or not entry.get("tables"):
                continue
            path = annex_page_path(entry)
            record = {**entry, "action": "별지", "effective_date": version["시행일자"],
                      "notice_date": version["발령일자"], "notice_number": version["발령번호"],
                      "sequence": version["행정규칙일련번호"]}
            page = criteria_page(record, [record], path, class_label="별지", coverage_members={} if coverage else None)
            (public / path).write_text(page.replace(FOOTER_LABEL_PLACEHOLDER, footer_label), encoding="utf-8")
            paths.add(path)
    return paths
