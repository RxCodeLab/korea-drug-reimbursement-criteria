import hashlib
import json
from collections.abc import Iterable
from pathlib import Path

from drug_criteria.infra.common import file_sha256


def normalized_set_sha256(directory: Path, files: Iterable[Path]) -> str:
    manifest = [(path.relative_to(directory).as_posix(), file_sha256(path)) for path in sorted(files)]
    return hashlib.sha256(json.dumps(manifest, separators=(",", ":")).encode("utf-8")).hexdigest()


def matches_ingest_run(database: Path, normalized: Path, database_hash: str) -> bool:
    try:
        run = json.loads(database.with_name("ingest-run.json").read_text(encoding="utf-8"))
        return (isinstance(run, dict) and run.get("db_sha256") == database_hash
                and run.get("normalized_sha256") == normalized_set_sha256(normalized, normalized.glob("*.json")))
    except (OSError, ValueError):
        return False
