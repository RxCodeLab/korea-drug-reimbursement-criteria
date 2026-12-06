from drug_criteria.cli import build_site as publication_cli
from drug_criteria.cli.ingest import main as run_ingest
from drug_criteria.search import indexes, mfds_indexes


def publish_search_indexes(monkeypatch, data_root, documents, names=None, *, hira_documents=()):
    names_path = data_root / "drug_class_names.json"
    if not names_path.exists():
        names_path.write_text('{"names": {}}', encoding="utf-8")

    def build(public, inputs):
        public.mkdir()
        index = indexes.build_index([*inputs.documents, *hira_documents], names)
        (public / "search-index.json").write_bytes(indexes.criteria_index_bytes(index))
        (public / "documents-index.json").write_bytes(indexes.document_index_bytes(index))
        return len(index), 0, 0, 0

    with monkeypatch.context() as patch:
        patch.setattr(publication_cli, "load_normalized", lambda path: documents)
        patch.setattr(publication_cli, "build_output", build)
        publication_cli.publish(data_root, data_root / "public")


def write_output(root, path, content):
    target = root / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(content)


def publish_mfds(public, items):
    return mfds_indexes.project_mfds(items, lambda path, content: write_output(public / "mfds", path, content))


def normalized_document():
    return {
        "schema_version": 1,
        "complete": True,
        "version": {
            "시행일자": "20250101",
            "발령번호": "2024-1",
            "발령일자": "20241231",
            "행정규칙일련번호": "seq-1",
            "행정규칙명": "test",
        },
        "attachments": [
            {"ordinal": 1, "original_name": "별지.hwpx", "sha256": "a" * 64, "role": "annex"},
            {"ordinal": 2, "original_name": "고시개정문.hwp", "sha256": "b" * 64, "role": "notice"},
        ],
        "entries": [
            {
                "action": "변경",
                "class_no": "219",
                "class_header": "[219] 기타",
                "title": "Dapagliflozin 경구제",
                "body": "다파글리플로진 급여기준",
                "attachment_ordinal": 1,
                "attachment_sha256": "a" * 64,
                "block_identity": "[219]dapagliflozin경구제",
            },
            {
                "action": "notice",
                "class_no": "",
                "class_header": "",
                "title": "고시개정문.hwp",
                "body": "고시 개정 내용",
                "attachment_ordinal": 2,
                "attachment_sha256": "b" * 64,
                "block_identity": "__notice__" + "b" * 64,
            },
        ],
    }


def search_db_document(digest: str = "c" * 64) -> dict:
    return {
        "version": {"시행일자": "20260401", "발령번호": "2026-92", "발령일자": "20260325",
                    "행정규칙일련번호": "9000000000001", "행정규칙명": "약제"},
        "attachments": [{
            "ordinal": 1, "source_url": "https://www.law.go.kr/file/1",
            "original_name": "별지.hwpx", "stored_name": "별지.hwpx", "format": "hwpx",
            "role": "annex", "size": 10, "sha256": digest, "status": "complete",
            "parser_version": "test", "parser_status": "complete",
        }],
        "entries": [{
            "action": "변경", "class_no": "219", "class_header": "[219] 기타",
            "title": "Dapagliflozin 경구제", "body": "급여 기준 본문",
            "attachment_ordinal": 1, "attachment_sha256": digest,
            "block_identity": "[219]dapagliflozin경구제",
        }],
    }


def ingest_search_documents(monkeypatch, database, documents):
    from drug_criteria.ingest import drug as ingest

    def parse_notices():
        for document in documents:
            document["complete"] = True
            ingest._write_version(document)
        return documents

    with monkeypatch.context() as patch:
        patch.setattr(ingest, "DB_PATH", database)
        patch.setattr(ingest, "NORMALIZED", database.parent / "normalized")
        patch.setattr(ingest, "DATA", database.parent)
        patch.setattr(ingest, "parse_notices", parse_notices)
        run_ingest()
