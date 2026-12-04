import json
from copy import deepcopy
from datetime import date
from decimal import Decimal
from pathlib import Path

from drug_criteria.contracts.paths import DATA
from drug_criteria.storage.rule_defaults import l2_mappings, rule_schema


def read_json(path):
    with Path(path).open(encoding="utf-8") as file:
        return json.load(file, parse_float=Decimal)


def load_revision(path, rule):
    with Path(path).open(encoding="utf-8") as file:
        for line in file:
            if not line.strip():
                continue
            revision = json.loads(line)
            if (revision["item_id"], revision["revision_id"]) == (rule["item_id"], rule["revision_id"]):
                return revision
    raise ValueError("L1 파일에서 규칙의 항목과 리비전을 찾을 수 없습니다.")


def load_rule_schema():
    return deepcopy(rule_schema())


def load_mappings():
    return deepcopy(l2_mappings())


def load_review_aliases(review_dir=None):
    path = (DATA / "rules" if review_dir is None else review_dir) / "aliases.json"
    try:
        return read_json(path)
    except FileNotFoundError:
        return {}


def split_review_aliases(entries):
    confirmed = {}
    proposals = []
    for kind, names in entries.items():
        for name, entry in names.items():
            if not isinstance(entry, (str, dict)):
                raise ValueError("별칭 대응값의 형식이 올바르지 않습니다.")
            target = entry if isinstance(entry, str) else entry["target"]
            if not isinstance(target, str) or not target.strip():
                raise ValueError("별칭 대응 이름을 입력해야 합니다.")
            confirmation = None if isinstance(entry, str) else entry.get("confirmed_by_user")
            if confirmation is None:
                proposals.append((kind, name, target))
                continue
            if not isinstance(confirmation, str) or len(confirmation) != 8 or not (confirmation.isascii() and confirmation.isdecimal()):
                raise ValueError("별칭 확인일은 YYYYMMDD 형식이어야 합니다.")
            try:
                date.fromisoformat(confirmation)
            except ValueError:
                raise ValueError("별칭 확인일이 올바른 날짜여야 합니다.") from None
            confirmed.setdefault(kind, {})[name] = target
    return confirmed, proposals
