from drug_criteria.contracts.criterion_text import criterion_wraps
from drug_criteria.ingest.paragraphs import with_source_paragraphs
from drug_criteria.storage.criteria_db import with_ingested_wraps
from drug_criteria.contracts.publication import PublicationRecords


def prepare_publication_records(data_root, documents, hira_documents, hira_as_of, snapshot):
    if snapshot is None:
        prepared = []
        for document in documents:
            source = with_source_paragraphs(document, data_root / "raw")
            attachments = {item["ordinal"]: item for item in source["attachments"]}
            prepared.append({**document, "entries": [
                {**entry, "criterion_wraps": criterion_wraps(entry, attachments[entry["attachment_ordinal"]])}
                for entry in document["entries"]
            ]})
    else:
        prepared = with_ingested_wraps(documents, data_root / "criteria.db")
    return PublicationRecords(prepared, hira_documents, hira_as_of, snapshot)
