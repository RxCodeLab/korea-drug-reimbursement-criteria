import json
from pathlib import Path


CONTRACT_PATH = Path(__file__).with_name("lookup_scoring.json")
SCORING = json.loads(CONTRACT_PATH.read_text(encoding="utf-8"))
