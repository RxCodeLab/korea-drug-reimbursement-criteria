from drug_criteria.contracts.criterion_text import criterion_wraps
from drug_criteria.ingest.paragraphs import with_source_paragraphs


def with_source_wraps(documents, raw):
    prepared = []
    for document in documents:
        source = with_source_paragraphs(document, raw)
        attachments = {item["ordinal"]: item for item in source["attachments"]}
        entries = []
        for entry in document["entries"]:
            entry = {key: value for key, value in entry.items() if key != "criterion_wraps"}
            entries.append({**entry, "criterion_wraps": criterion_wraps(entry, attachments[entry["attachment_ordinal"]])})
        prepared.append({**document, "entries": entries})
    return prepared
