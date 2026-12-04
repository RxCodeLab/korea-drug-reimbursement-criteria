import json
from pathlib import Path

from drug_criteria.contracts.publication import PublicationRecords
from drug_criteria.infra.common import atomic_json, file_sha256
from drug_criteria.storage.fingerprints import normalized_set_sha256
from drug_criteria.storage.hira_snapshot import MANIFEST, SNAPSHOT, digest


PUBLICATION_INPUTS = "publication-inputs.json"
SCHEMA_VERSION = 2


class PublicationInputError(RuntimeError):
    def __init__(self):
        super().__init__("게시 입력을 확인할 수 없습니다. `python ingest.py`를 실행하세요.")


def hira_input_hashes(data_root: Path) -> dict[str, str]:
    return {name: file_sha256(data_root / name) for name in (SNAPSHOT, MANIFEST)
            if (data_root / name).exists()}


def write_publication(data_root: Path, normalized_sha256: str, records: PublicationRecords) -> None:
    wraps = {document["version"]["행정규칙일련번호"]: [
        list(entry["criterion_wraps"].items()) for entry in document["entries"]
    ] for document in records.documents}
    payload = {
        "schema_version": SCHEMA_VERSION,
        "normalized_sha256": normalized_sha256,
        "hira_inputs": hira_input_hashes(data_root),
        "hira_as_of": records.hira_as_of,
        "db_sha256": records.database_sha256,
        "criterion_wraps": wraps,
        "hira_documents": records.hira_documents,
    }
    atomic_json(data_root / PUBLICATION_INPUTS, {**payload, "payload_sha256": digest(payload)})


def read_wraps(pairs: list) -> dict[int, str]:
    if not isinstance(pairs, list) or any(
        not isinstance(pair, list) or len(pair) != 2 or type(pair[0]) is not int or pair[0] < 1
        or pair[1] not in ("", " ") for pair in pairs
    ):
        raise PublicationInputError()
    wraps = dict(pairs)
    if len(wraps) != len(pairs):
        raise PublicationInputError()
    return wraps


def read_publication(data_root: Path, documents: list[dict]) -> PublicationRecords | None:
    path = data_root / PUBLICATION_INPUTS
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as error:
        raise PublicationInputError() from error

    normalized = data_root / "normalized"
    try:
        if not isinstance(data, dict) or data["schema_version"] != SCHEMA_VERSION:
            raise PublicationInputError()
        if data.pop("payload_sha256") != digest(data):
            raise PublicationInputError()
        wraps, hira = data["criterion_wraps"], data["hira_documents"]
        as_of, database = data["hira_as_of"], data["db_sha256"]
        if (not isinstance(wraps, dict) or not isinstance(hira, list)
                or any(not isinstance(document, dict) for document in hira)
                or (as_of is not None and not isinstance(as_of, str))
                or (database is not None and not isinstance(database, str))):
            raise PublicationInputError()
        if data["hira_inputs"] != hira_input_hashes(data_root):
            raise PublicationInputError()
        if data["normalized_sha256"] != normalized_set_sha256(normalized, normalized.glob("*.json")):
            return None
        sequences = [document["version"]["행정규칙일련번호"] for document in documents]
        if wraps.keys() != set(sequences) or any(not isinstance(rows, list) for rows in wraps.values()):
            raise PublicationInputError()
        prepared = [{**document, "entries": [
            {**entry, "criterion_wraps": read_wraps(joins)}
            for entry, joins in zip(document["entries"], wraps[sequence], strict=True)
        ]} for sequence, document in zip(sequences, documents, strict=True)]
    except (KeyError, TypeError, ValueError) as error:
        raise PublicationInputError() from error
    return PublicationRecords(prepared, hira, as_of, database)
