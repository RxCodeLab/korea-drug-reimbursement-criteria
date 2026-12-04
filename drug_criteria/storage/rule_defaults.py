import json
from decimal import Decimal
from functools import cache
from pathlib import Path


@cache
def rule_schema():
    path = Path(__file__).resolve().parents[1]
    return json.loads((path / "rules/schema/l3_rule.schema.json").read_text(encoding="utf-8"),
                      parse_float=Decimal)


@cache
def l2_mappings():
    path = Path(__file__).resolve().parents[1] / "ontology/l2_mappings.json"
    return json.loads(path.read_text(encoding="utf-8"))["mappings"]
