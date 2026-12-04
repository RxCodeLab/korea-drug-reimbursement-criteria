import os
from tempfile import NamedTemporaryFile
from urllib.parse import urlsplit

from drug_criteria.infra.common import atomic_json, has_credential_query, validate_credential_fields


def safe_url(url):
    return not has_credential_query(url) and urlsplit(url).scheme == "https"


def source_allowed(url):
    return isinstance(url, str) and url.startswith("https://") and safe_url(url)


def checked_urls(value):
    return validate_credential_fields(value, replacement="[인증 주소 제외]")


def write_checked_json(path, value):
    validate_credential_fields(value)
    atomic_json(path, value)


def write_manifest(path, value):
    atomic_json(path, checked_urls(value))


def write_bytes(path, payload):
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=path.parent, delete=False, delete_on_close=False) as stream:
        try:
            stream.write(payload)
            stream.close()
            os.replace(stream.name, path)
        finally:
            if os.path.exists(stream.name):
                os.unlink(stream.name)
