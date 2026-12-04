import pytest

from drug_criteria.cli.ingest import main as run_ingest
from drug_criteria.ingest import drug as ingest


@pytest.fixture
def ingest_normalized(monkeypatch, tmp_path):
    def run(normalized, documents):
        with monkeypatch.context() as patch:
            patch.setattr(ingest, "DATA", normalized.parent)
            patch.setattr(ingest, "NORMALIZED", normalized)
            patch.setattr(ingest, "DB_PATH", normalized.parent / "criteria.db")
            patch.setattr(ingest, "parse_notices", lambda: documents)
            run_ingest()

    return run
