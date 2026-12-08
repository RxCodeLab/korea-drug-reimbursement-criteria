import json
from pathlib import Path


CONTRACT_PATH = Path(__file__).with_name("lookup_scoring.json")
SCORING = json.loads(CONTRACT_PATH.read_text(encoding="utf-8"))

LOOKUP_VERSION = 3


def packed_terms(postings):
    """Store each sorted term as a shared prefix length and a suffix."""
    previous = ""
    rows = []
    for term, (weight, targets) in sorted(postings.items()):
        prefix = next((index for index, pair in enumerate(zip(previous, term)) if pair[0] != pair[1]),
                      min(len(previous), len(term)))
        rows.append([prefix, term[prefix:], weight, targets])
        previous = term
    return rows


def unpack_terms(rows):
    terms = {}
    previous = ""
    message = "유사 기준 자료 형식을 확인할 수 없습니다."
    for row in rows:
        if (not isinstance(row, list) or len(row) != 4 or type(row[0]) is not int
                or not 0 <= row[0] <= len(previous) or not isinstance(row[1], str) or not row[1]):
            raise ValueError(message)
        prefix, suffix, weight, targets = row
        term = previous[:prefix] + suffix
        if term in terms:
            raise ValueError(message)
        terms[term] = [weight, targets]
        previous = term
    return terms
