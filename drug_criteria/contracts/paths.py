from pathlib import Path


BASE = Path(__file__).resolve().parents[2]
DATA = BASE / "data"
RAW = DATA / "raw"
DB_PATH = DATA / "criteria.db"
LEDGER_SUCCESSIONS = DATA / "coverage" / "ledger_successions.json"
