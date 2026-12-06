import json
import sqlite3

import pytest

from drug_criteria.storage.mfds_db import build, release_notes
from drug_criteria.sources.mfds.collector import merge_history, merge_item_docs

OBSERVED = "2026-10-03T00:00:00Z"


@pytest.fixture
def source(tmp_path):
    items = tmp_path / "items"
    merge_item_docs({"ITEM_SEQ": "1", "EE_DOC_DATA": "효능", "UD_DOC_DATA": "용법"}, items, OBSERVED)
    merge_item_docs({"ITEM_SEQ": "2", "EE_DOC_DATA": "효능"}, items, OBSERVED)
    cautions = tmp_path / "cautions.jsonl"
    rows = [{"item_seq": str(seq), "text": value, "doc_id": "", "observed_at": OBSERVED}
            for seq, value in [(1, "주의"), (2, "")]]
    cautions.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
    return items, cautions, tmp_path / "mfds.db"


def test_build_mfds_db_creates_expected_tables(source):
    items, cautions, output = source
    assert build(output, items, cautions) == {
        "products": 2, "indications": 2, "usages": 1, "cautions": 1, "build_info": 16,
    }
    with sqlite3.connect(output) as con:
        assert con.execute("PRAGMA foreign_key_check").fetchall() == []
        assert con.execute("SELECT item_seq, revision_no, text FROM usages").fetchall() == [("1", 0, "용법")]
        assert con.execute("SELECT item_seq, text FROM cautions").fetchall() == [("1", "주의")]


@pytest.mark.parametrize(("field", "value"), [
    ("schema_version", 2),
    ("usage_revisions", {}),
    ("permit_date", "20260230"),
    ("source_url", "https://example.com/?SERVICEKEY="),
    ("item_name", None),
])
def test_schema_mismatch_preserves_existing_database(source, field, value):
    items, cautions, output = source
    build(output, items, cautions)
    before = output.read_bytes()
    path = items / "1.json"
    record = json.loads(path.read_bytes())
    record[field] = value
    path.write_text(json.dumps(record), encoding="utf-8")
    with pytest.raises(ValueError):
        build(output, items, cautions)
    assert output.read_bytes() == before
    assert not list(output.parent.glob("*.tmp"))


@pytest.mark.parametrize(("field", "value", "error"), [
    ("observed_at", "20261003", ValueError),
    ("source_url", "https://example.com/?token=", ValueError),
    ("text", "자세한 내용은 https://example.test/?item=1&amp;%73erviceKey=fixture 참조", ValueError),
    ("item_seq", "3", sqlite3.IntegrityError),
])
def test_invalid_cautions_prevent_database_publication(source, field, value, error):
    items, cautions, output = source
    caution = json.loads(cautions.read_text(encoding="utf-8").splitlines()[0])
    caution[field] = value
    cautions.write_text(json.dumps(caution) + "\n", encoding="utf-8")
    with pytest.raises(error):
        build(output, items, cautions)
    assert not output.exists()


def test_snapshot_reports_current_verification_and_history_status_separately(source):
    items, cautions, output = source
    merge_history("1", [], items, OBSERVED)
    merge_history("2", [], items, OBSERVED)
    legacy = items / "2.json"
    record = json.loads(legacy.read_bytes())
    record.pop("history_fetched_at_verified")
    legacy.write_text(json.dumps(record), encoding="utf-8")
    (items.parent / "history-queue.json").write_text(json.dumps({
        "EE": {"cursor": "2", "retry_after": {}},
        "UD": {"cursor": "1", "retry_after": {"1": OBSERVED}},
    }))
    build(output, items, cautions, current_full_verified=True)
    with sqlite3.connect(output) as con:
        info = dict(con.execute("SELECT key, value FROM build_info"))
    assert info["current_full_verified"] == "true"
    assert {key: value for key, value in info.items() if key.startswith("history_")} == {
        "history_ee_complete": "1", "history_ee_pending": "1", "history_ee_failed": "0",
        "history_ee_not_applicable": "0", "history_ud_complete": "0", "history_ud_pending": "0",
        "history_ud_failed": "1", "history_ud_not_applicable": "1",
    }
    notes = release_notes(output)
    assert "전량 열거 검증 여부 · 확인" in notes
    assert "효능·효과 이력 · 완료 1건, 대기 1건" in notes
    assert "용법·용량 이력 · 완료 0건, 대기 0건, 최근 시도 실패 1건" in notes
