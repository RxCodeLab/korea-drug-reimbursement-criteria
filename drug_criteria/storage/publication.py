import json
from pathlib import Path

from drug_criteria.contracts.publication import PublicationRecords
from drug_criteria.infra.common import atomic_json, file_sha256
from drug_criteria.storage.fingerprints import normalized_set_sha256
from drug_criteria.storage.hira_snapshot import MANIFEST, SNAPSHOT


PUBLICATION_INPUTS = "publication-inputs.json"


def hira_input_hashes(data_root: Path) -> dict[str, str]:
    return {name: file_sha256(data_root / name) for name in (SNAPSHOT, MANIFEST)
            if (data_root / name).exists()}


def write_publication(data_root: Path, normalized_sha256: str, records: PublicationRecords) -> None:
    wraps = {document["version"]["행정규칙일련번호"]: [
        list(entry["criterion_wraps"].items()) for entry in document["entries"]
    ] for document in records.documents}
    atomic_json(data_root / PUBLICATION_INPUTS, {
        "schema_version": 1,
        "normalized_sha256": normalized_sha256,
        "hira_inputs": hira_input_hashes(data_root),
        "hira_as_of": records.hira_as_of,
        "db_sha256": records.database_sha256,
        "criterion_wraps": wraps,
        "hira_documents": records.hira_documents,
    })


def read_publication(data_root: Path, documents: list[dict]) -> PublicationRecords | None:
    path = data_root / PUBLICATION_INPUTS
    if not path.exists():
        return None
    data = json.loads(path.read_text(encoding="utf-8"))
    normalized = data_root / "normalized"
    if (data.get("schema_version") != 1
            or data["normalized_sha256"] != normalized_set_sha256(normalized, normalized.glob("*.json"))
            or data["hira_inputs"] != hira_input_hashes(data_root)):
        return None
    wraps = data["criterion_wraps"]
    prepared = [{**document, "entries": [
        {**entry, "criterion_wraps": dict(joins)} for entry, joins in zip(
            document["entries"], wraps[document["version"]["행정규칙일련번호"]], strict=True)
    ]} for document in documents]
    return PublicationRecords(prepared, data["hira_documents"], data["hira_as_of"], data["db_sha256"])
