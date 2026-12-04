import hashlib
import json

from drug_criteria.infra.common import atomic_json


SNAPSHOT = "hira_drug_baselines.json"
MANIFEST = "hira_drug_baselines.manifest.json"


def digest(value):
    encoded = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(encoded).hexdigest()



def read_snapshot(data, *, required=False):
    snapshot, manifest = data / SNAPSHOT, data / MANIFEST
    if not required and not snapshot.exists() and not manifest.exists():
        return None
    return (
        json.loads(snapshot.read_text(encoding="utf-8")),
        json.loads(manifest.read_text(encoding="utf-8")),
    )


def write_snapshot(data, rows, manifest):
    atomic_json(data / SNAPSHOT, rows)
    atomic_json(data / MANIFEST, manifest)
