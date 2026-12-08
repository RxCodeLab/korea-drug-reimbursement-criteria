import json
from pathlib import Path


PLACEMENT_PATH = Path(__file__).with_name("instruction_placements.json")
INSTRUCTION_PLACEMENTS = {
    (entry["attachment_sha256"], entry["instruction"], entry["instruction_sha256"]): entry
    for entry in json.loads(PLACEMENT_PATH.read_text(encoding="utf-8"))["placements"]
}
