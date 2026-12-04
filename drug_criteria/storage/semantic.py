import fcntl
import os
import tempfile
from pathlib import Path
from urllib.parse import parse_qsl, urlsplit

from drug_criteria.infra.common import atomic_json, has_credential_query


def safe_url(url):
    if not isinstance(url, str):
        return None
    try:
        parts = urlsplit(url)
        keys = {key.casefold() for key, _ in parse_qsl(parts.query, keep_blank_values=True)}
        if (parts.scheme in {"https", "http"} and parts.hostname
                and not parts.username and not parts.password and not has_credential_query(url)
                and "servicekey" not in keys):
            return url
    except ValueError:
        pass
    return None


def atomic_bytes(path, data):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as temp:
        temporary = Path(temp.name)
        try:
            temp.write(data)
            temp.close()
            os.replace(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)


def write_index(output, manifest, binary):
    with (output / "index.lock").open("a") as lock:
        fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
        atomic_bytes(output / "index.bin", binary)
        atomic_json(output / "index.json", manifest)
