from dataclasses import dataclass
from hashlib import sha256

from drug_criteria.contracts.site_series import notice_attribution


class SourceParagraphError(RuntimeError):
    pass


class PublicationInputError(RuntimeError):
    def __init__(self, message="게시 입력을 확인할 수 없습니다. `python ingest.py`를 실행하세요."):
        super().__init__(message)


class HiraPublicationError(RuntimeError):
    pass


@dataclass(frozen=True)
class PublicationRecords:
    documents: list[dict]
    hira_documents: list[dict]
    hira_excluded_ids: frozenset[str] = frozenset()


def hira_document(row: dict) -> dict:
    class_no = row["class_no"]
    url = row["popup_url"]
    checksum = row["popup_sha256"]
    revision = sha256(f"{row['item_id']}|{row['effective']}|{row['text']}".encode()).hexdigest()[:16]
    return {
        "version": {
            "행정규칙일련번호": f"hira-{revision}",
            "시행일자": row["effective"],
            "발령번호": row["notice_no"],
            "발령일자": row["issued"],
        },
        "attachments": [{"ordinal": 1, "original_name": "건강보험심사평가원 보험인정기준",
                         "sha256": checksum, "hira_url": url}],
        "entries": [{
            "title": row["title"], "body": row["text"], "action": "기준",
            "class_no": class_no, "class_header": f"[{class_no}]",
            "block_identity": row["item_id"], "attachment_ordinal": 1,
            "attachment_sha256": checksum, "hira_url": url,
            "attribution": notice_attribution(row["notice_no"], url),
            **({"valid_to": row["valid_to"]} if row.get("valid_to") else {}),
        }],
    }
