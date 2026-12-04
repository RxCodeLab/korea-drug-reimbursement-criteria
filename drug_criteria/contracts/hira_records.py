import hashlib


def date_provenance(issued=None, posted=None):
    return {"issued": issued, "posted": posted,
            "date_basis": "issued" if issued else "posted" if posted else "unknown"}


def sha256(body):
    return hashlib.sha256(body).hexdigest()
