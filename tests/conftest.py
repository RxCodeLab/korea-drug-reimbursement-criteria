import pytest

from drug_criteria.cli.ingest import main as run_ingest
from drug_criteria.ingest import drug as ingest


@pytest.fixture
def site_class_names(tmp_path):
    path = tmp_path / "drug_class_names.json"
    path.write_text('{"names": {}}', encoding="utf-8")
    return path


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
