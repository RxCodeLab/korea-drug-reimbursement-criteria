from __future__ import annotations

from pathlib import Path
from urllib.parse import quote

from drug_criteria.contracts.criterion_text import (
    manual_wrap_candidates, needs_source_paragraphs, paragraph_evidence, verified_manual_wraps,
)
from drug_criteria.contracts.publication import SourceParagraphError
from drug_criteria.parsing.documents import source_paragraph_text
from drug_criteria.sources.law.renditions import verified_attachment


def with_source_paragraphs(document: dict, raw: Path) -> dict:
    ordinals = {entry["attachment_ordinal"] for entry in document["entries"] if needs_source_paragraphs(entry)}
    version = document["version"]
    legacy = raw / f"{version['시행일자']}_{version['발령번호'].replace('/', '-')}"
    sequence = quote(version["행정규칙일련번호"], safe="")
    directories = (legacy.with_name(f"{legacy.name}_{sequence}"), legacy)
    attachments = []
    for attachment in document.get("attachments", ()):
        ordinal = attachment["ordinal"]
        manual = {
            (entry["block_identity"], entry["action"], entry.get("row_ordinal", 1)): candidates
            for entry in document["entries"] if entry["attachment_ordinal"] == ordinal
            if (candidates := list(manual_wrap_candidates(entry, attachment)))
        } if attachment.get("cell_tables") else {}
        if (ordinal in ordinals or manual) and attachment.get("format") in {"hwp", "hwpx"}:
            for directory in directories:
                try:
                    path, content = verified_attachment(directory, attachment)
                    body, cells, shapes = source_paragraph_text(path, content, include_manual_breaks=bool(manual))
                    if manual:
                        wraps = {key: verified_manual_wraps(candidates, cells) for key, candidates in manual.items()}
                        attachment = {**attachment, "manual_wraps": wraps}
                    evidence = paragraph_evidence(body)
                    shape_evidence = {origin: paragraph_evidence(text.replace("\uf0fc", "✔"))
                                      for origin, text in shapes.items()}
                except (OSError, RuntimeError):
                    continue
                attachment = {**attachment, "source_paragraphs": evidence, "shape_paragraphs": shape_evidence}
                break
            else:
                raise SourceParagraphError(
                    f"고시 {version['발령번호']}의 첨부 문단을 확인할 수 없습니다. "
                    f"첨부파일을 확인한 뒤 `python ingest.py`를 실행하세요. 첨부파일은 {attachment['stored_name']}입니다."
                )
        attachments.append(attachment)
    return {**document, "attachments": attachments}
