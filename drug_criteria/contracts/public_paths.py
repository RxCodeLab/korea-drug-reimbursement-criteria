import hashlib


def annex_page_path(entry: dict) -> str:
    identifier = hashlib.sha256(entry["block_identity"].encode()).hexdigest()[:16]
    return f"criteria/annex-{identifier}.html"
