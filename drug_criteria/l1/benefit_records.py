import hashlib
import json
import re
import unicodedata
from functools import lru_cache

from drug_criteria.contracts.text_normalization import normalize_punctuation
from drug_criteria.infra.common import validate_credential_fields


SERIES = "mohw_benefit"


@lru_cache(maxsize=16384)
def key_text(text):
    value = normalize_punctuation(unicodedata.normalize("NFKC", text)).casefold()
    return re.sub(r"\s+", "", value)


def item_key(entry):
    return (tuple(key_text(part) for part in entry["path"]),
            key_text(entry["항목"]), key_text(entry["제목"]))


def item_id(key):
    encoded = json.dumps(key, ensure_ascii=False, separators=(",", ":")).encode()
    return f"{SERIES}:{hashlib.sha256(encoded).hexdigest()[:24]}"


def revision_id(identifier, valid_from, text):
    return hashlib.sha256(f"{identifier}|{valid_from or ''}|{text}".encode()).hexdigest()[:16]


def make_revision(identifier, entry, start, text, action, source):
    validate_credential_fields(source)
    return {
        "series": SERIES, "item_id": identifier, "revision_id": revision_id(identifier, start, text),
        "valid_from": start, "valid_to": None, "status": "deleted" if action == "삭제" else "in_force",
        "action": action, "title": entry["제목"], "path": entry["path"], "text": text,
        "source": source, "supersedes": None,
    }


def record_issue(issues, entry, reason, **details):
    issues.append({"series": SERIES, "reason": reason, "source": entry["source"], **details})


def observed_source(entry):
    return dict(entry["source"], baseline_missing=True, observed_prior_text=True,
                start_unknown=True, observation_kind="comparison_prior", locator=entry["locator"]["old"])


def notice_entries(document):
    def key(entry):
        source = entry["source"]
        span = entry["locator"]["comparison"]
        return (source["attachment_ordinal"], span["table"], span["rows"][0])
    return sorted(document["entries"], key=key)


def flag_uncertainty(revision, effective):
    source = revision["source"]
    source.update(end_unknown=True, unverified_from=min(effective, source.get("unverified_from", effective)))
