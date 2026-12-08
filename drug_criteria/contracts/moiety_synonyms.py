import json
from pathlib import Path


SYNONYM_PATH = Path(__file__).with_name("moiety_synonyms.json")
CLASS_PATH = Path(__file__).with_name("moiety_classes.json")
CORRECTION_PATH = Path(__file__).with_name("permit_corrections.json")
MOIETY_SYNONYMS = {entry["name"]: entry["moiety"]
                   for entry in json.loads(SYNONYM_PATH.read_text(encoding="utf-8"))["synonyms"]}
MOIETY_COMPOSITIONS = {frozenset(entry["parts"]): entry["moiety"]
                       for entry in json.loads(SYNONYM_PATH.read_text(encoding="utf-8")).get("compositions", ())}
MOIETY_KEPT = frozenset(entry["name"] for entry in json.loads(SYNONYM_PATH.read_text(encoding="utf-8")).get("kept", ()))
MOIETY_CLASSES = json.loads(CLASS_PATH.read_text(encoding="utf-8"))["classes"]
PERMIT_CORRECTIONS = {entry["item_seq"]: entry
                      for entry in json.loads(CORRECTION_PATH.read_text(encoding="utf-8"))["corrections"]}
CODE_CORRECTIONS = {entry["ingredient_code"]: entry["moiety"]
                    for entry in json.loads(CORRECTION_PATH.read_text(encoding="utf-8")).get("ingredient_codes", ())}
