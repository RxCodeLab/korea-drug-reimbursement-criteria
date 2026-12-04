from dataclasses import dataclass


class SourceParagraphError(RuntimeError):
    pass


@dataclass(frozen=True)
class PublicationRecords:
    documents: list[dict]
    hira_documents: list[dict]
    hira_as_of: str | None
    database_sha256: str | None
