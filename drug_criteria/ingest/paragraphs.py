from __future__ import annotations

from pathlib import Path
from urllib.parse import quote

from drug_criteria.contracts.criterion_text import needs_source_paragraphs, paragraph_evidence
from drug_criteria.contracts.publication import SourceParagraphError
from drug_criteria.parsing.documents import source_paragraph_text
from drug_criteria.sources.law.renditions import verified_attachment


def with_source_paragraphs(document: dict, raw: Path) -> dict:
    ordinals = {entry["attachment_ordinal"] for entry in document["entries"] if needs_source_paragraphs(entry)}
    if not ordinals:
        return document
    version = document["version"]
    legacy = raw / f"{version['시행일자']}_{version['발령번호'].replace('/', '-')}"
    sequence = quote(version["행정규칙일련번호"], safe="")
    directories = (legacy.with_name(f"{legacy.name}_{sequence}"), legacy)
    attachments = []
    for attachment in document.get("attachments", ()):
        if attachment["ordinal"] in ordinals and attachment.get("format") in {"hwp", "hwpx"}:
            for directory in directories:
                try:
                    path, content = verified_attachment(directory, attachment)
                    evidence = paragraph_evidence(source_paragraph_text(path, content))
                except (OSError, RuntimeError):
                    continue
                attachment = {**attachment, "source_paragraphs": evidence}
                break
            else:
                raise SourceParagraphError(
                    f"고시 {version['발령번호']}의 첨부 문단을 확인할 수 없습니다. "
                    f"첨부파일을 확인한 뒤 `python ingest.py`를 실행하세요. 첨부파일은 {attachment['stored_name']}입니다."
                )
        attachments.append(attachment)
    return {**document, "attachments": attachments}
