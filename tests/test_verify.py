from __future__ import annotations

import hashlib
import json
import sqlite3
from pathlib import Path

import pytest

from drug_criteria.search.mfds_indexes import build_mfds_public
from drug_criteria.storage.mfds_public import iter_mfds_records
from drug_criteria.search.indexes import build_index
from drug_criteria.storage.normalized import load_normalized

from drug_criteria.parsing import documents
from drug_criteria.ingest import drug as ingest
from drug_criteria.verify import runner as verify
from drug_criteria.sources.mfds.collector import merge_item

DIGEST = "b" * 64
PUBLICATION_TEXT = "[신설]\n[142] 분류\n[142] A 주사제 (품명: 예시주)\n1. 기준"


def _attachment(ordinal: int, role: str, status: str = "complete") -> dict:
    return {
        "ordinal": ordinal,
        "source_url": f"https://www.law.go.kr/file/{ordinal}",
        "original_name": f"{role}.hwpx",
        "stored_name": f"{role}.hwpx",
        "format": "hwpx",
        "role": role,
        "size": 10,
        "sha256": DIGEST,
        "status": "complete",
        "parser_version": documents.PARSER_VERSION,
        "parser_status": status,
    }


def _entry(title: str, body: str, ordinal: int = 1, class_no: str = "142") -> dict:
    return {
        "action": "신설",
        "class_no": class_no,
        "class_header": f"[{class_no}] 분류",
        "title": title,
        "body": body,
        "attachment_ordinal": ordinal,
        "attachment_sha256": DIGEST,
        "block_identity": ingest.norm_title(class_no, title),
    }


def _document(entries: list[dict], attachments: list[dict] | None = None) -> dict:
    return {
        "schema_version": 1,
        "complete": True,
        "version": {"시행일자": "20260901", "발령번호": "2026-176", "발령일자": "20260828",
                    "행정규칙일련번호": "2100000284388", "행정규칙명": "약제"},
        "attachments": attachments or [_attachment(1, "annex")],
        "entries": entries,
    }


@pytest.fixture
def class_names_table(tmp_path):
    source = {
        "title": "의약품분류표", "issuer": "식품의약품안전처", "rule": "예규 제223호",
        "effective": "20260223", "url": "https://www.law.go.kr/",
    }
    path = tmp_path / "drug_class_names.json"
    path.write_text(json.dumps({"source": source, "names": {"123": "자율신경제"}}), encoding="utf-8")
    return path


def test_class_name_check_covers_notices_and_published_hira_rows(class_names_table):
    notices = [_document([_entry("고시 기준", "본문")])]
    hira_rows = [{"class_no": "123"}, {"class_no": "일반원칙"}, {"class_no": "미상"}]
    assert verify.validate_class_names(notices, hira_rows, class_names_table) == []

    notices[0]["entries"][0]["class_header"] = "[142]"
    hira_rows.append({"class_no": "999"})
    errors = verify.validate_class_names(notices, hira_rows, class_names_table)
    assert len(errors) == 2
    assert "[142]" in errors[0] and "[999]" in errors[1]


def test_class_name_check_rejects_missing_source_field_and_invalid_key(class_names_table):
    table = json.loads(class_names_table.read_text(encoding="utf-8"))
    del table["source"]["url"]
    table["names"]["24"] = "잘못된 번호"
    class_names_table.write_text(json.dumps(table), encoding="utf-8")

    errors = verify.validate_class_names([], [], class_names_table)
    assert len(errors) == 2
    assert "[url]" in errors[0] and "[24]" in errors[1]


def test_boundary_check_rejects_body_swallowed_into_title() -> None:
    title = "Sirolimus시럽제 (품명:라파뮨 시럽) " + "식품의약품안전처장이 인정한 범위 내에서 투여 시 약값 전액을 환자가 부담토록 함. " * 4
    errors = verify.entry_boundary_errors(_document([_entry(title, "본문")]))
    assert len(errors) == 1 and "200자" in errors[0]


def test_boundary_check_rejects_foreign_item_header_inside_body() -> None:
    body = "식품의약품안전처장이 인정한 범위\n[222]\nBudesonide 흡입제\n허가사항 범위 내에서"
    errors = verify.entry_boundary_errors(_document([_entry("Sirolimus시럽제 (품명:라파뮨 시럽)", body)]))
    assert len(errors) == 1 and "[222]" in errors[0]


def test_boundary_check_rejects_annex_inside_body() -> None:
    body = "사전 승인을 받은 경우에 한하여 인정함.\n[별지 3]\n다제내성결핵 치료 신약 사전심사 절차"
    errors = verify.entry_boundary_errors(_document([_entry("Ravulizumab 주사제 (품명: 울토미리스주)", body)]))
    assert len(errors) == 1 and "[별지 3]" in errors[0]


def test_boundary_check_rejects_class_header_of_another_class() -> None:
    entry = {**_entry("Daptomycin 주사제 (품명: 펜토신주)", "본문"), "class_no": "611", "class_header": "[218] 동맥경화용제"}
    errors = verify.entry_boundary_errors(_document([entry]))
    assert len(errors) == 1 and "[611]" in errors[0]


def test_boundary_check_rejects_required_attachment_without_entries() -> None:
    attachments = [_attachment(1, "annex"), _attachment(2, "notice"), _attachment(3, "qa")]
    errors = verify.entry_boundary_errors(_document([_entry("A(품명: 가)", "본문", ordinal=1)], attachments))
    assert len(errors) == 1 and "notice.hwpx" in errors[0]
    not_selected = [_attachment(1, "annex"), _attachment(2, "notice", status="not_selected")]
    assert verify.entry_boundary_errors(_document([_entry("A(품명: 가)", "본문")], not_selected)) == []


def test_boundary_check_accepts_clean_document() -> None:
    document = _document([
        _entry("Sirolimus시럽제 (품명:라파뮨 시럽)", "식품의약품안전처장이 인정한 범위\n - 장기이식거부 반응"),
        _entry("Budesonide 흡입제", "허가사항 범위 내에서 인정함.", class_no="222"),
    ])
    assert verify.entry_boundary_errors(document) == []


@pytest.fixture
def built_database(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, dict[str, dict]]:
    document = _document([
        _entry("Sirolimus시럽제 (품명:라파뮨 시럽)", "식품의약품안전처장이 인정한 범위"),
        _entry("Budesonide 흡입제", "허가사항 범위 내에서 인정함.", class_no="222"),
    ])
    database = tmp_path / "criteria.db"
    monkeypatch.setattr(ingest, "DB_PATH", database)
    monkeypatch.setattr(verify, "DB_PATH", database)
    ingest._rebuild_database([document])
    return database, {document["version"]["행정규칙일련번호"]: document}


def test_database_check_accepts_matching_index(built_database: tuple[Path, dict[str, dict]]) -> None:
    _, normalized = built_database
    assert verify.validate_database(normalized) == []


def test_database_check_accepts_distinct_actions_for_the_same_attachment_and_title(
    built_database: tuple[Path, dict[str, dict]],
) -> None:
    _, normalized = built_database
    (document,) = normalized.values()
    document["entries"].append({**document["entries"][0], "action": "삭제"})

    assert ingest._rebuild_database([document]) == (1, 3)
    assert verify.validate_database(normalized) == []


def test_database_check_rejects_changed_notice_number_and_effective_date(built_database):
    database, normalized = built_database
    assert verify.validate_database(normalized) == []
    with sqlite3.connect(database) as con:
        con.execute("UPDATE versions SET 발령번호 = ?, 효력일 = ?", ("2099-1", "20990101"))
    errors = verify.validate_database(normalized)
    assert len(errors) == 1 and "발령번호, 시행일자" in errors[0]


@pytest.mark.parametrize(
    "update, parameters, diagnostic",
    [
        ("발령번호 = ?, 효력일 = ?", ("2099-1", "20990101"), "발령번호, 시행일자"),
        ("발령일자 = ?, 행정규칙명 = ?", ("20981231", "변경된 고시명"), "발령일자, 행정규칙명"),
        ("일련번호 = ?", ("3",), "누락 예=['2'] 추가 예=['3']"),
    ],
)
def test_database_check_rejects_changed_notice_without_entries(built_database, update, parameters, diagnostic):
    database, normalized = built_database
    other = _document([])
    other["version"]["행정규칙일련번호"] = "2"
    normalized["2"] = other
    ingest._rebuild_database(list(normalized.values()))
    assert verify.validate_database(normalized) == []
    with sqlite3.connect(database) as con:
        con.execute(f"UPDATE versions SET {update} WHERE 일련번호 = '2'", parameters)
    errors = verify.validate_database(normalized)
    assert len(errors) == 1 and diagnostic in errors[0]


def test_database_check_rejects_entry_set_mismatch(built_database: tuple[Path, dict[str, dict]]) -> None:
    _, normalized = built_database
    (document,) = normalized.values()
    document["entries"].append(_entry("Extra(품명: 추가)", "본문", class_no="259"))
    errors = verify.validate_database(normalized)
    assert len(errors) == 1 and "정규화 항목 3개" in errors[0]


def test_database_check_rejects_stale_fts_index(built_database: tuple[Path, dict[str, dict]]) -> None:
    """외부 content FTS는 count(*)로는 잡히지 않는 색인 누락을 잡아야 한다."""
    database, normalized = built_database
    con = sqlite3.connect(database)
    con.execute("DELETE FROM fts_data")
    con.execute("DELETE FROM fts_idx")
    con.execute("DELETE FROM fts_docsize")
    con.commit()
    con.close()
    errors = verify.validate_database(normalized)
    assert errors and all("FTS" in error or "SQLite" in error for error in errors)


def test_database_check_leaves_original_untouched(built_database: tuple[Path, dict[str, dict]]) -> None:
    """검증 관문은 검사 대상 DB를 쓰기 모드로 열지 않는다(임시 사본 검사)."""
    database, normalized = built_database
    before = database.read_bytes()
    mtime = database.stat().st_mtime_ns
    assert verify.validate_database(normalized) == []
    assert database.read_bytes() == before and database.stat().st_mtime_ns == mtime
    assert not list(database.parent.glob("*.db-*"))


@pytest.mark.parametrize("title", [
    "Ozanimod 경구제 (품명: 제포시아캡슐",
    "약제 ［용량",
    "약제 ([용량)]",
    "약제 ]",
])
def test_boundary_check_rejects_unbalanced_title_brackets(title: str) -> None:
    errors = verify.entry_boundary_errors(_document([_entry(title, "본문")]))
    assert len(errors) == 1 and "괄호" in errors[0]


def test_boundary_check_preserves_documented_valganciclovir_typo() -> None:
    title = "Valganciclovir 경구제 (품명: 발싸이트정450밀리그람 등, 발싸이트액제용분말))"
    attachment_sha256 = "c0804889354b803a880da007b8e0421922bed0638fdcd87657d88094484ac79f"
    entry = {**_entry(title, "본문", class_no="629"), "attachment_sha256": attachment_sha256}
    document = _document([entry])
    document["version"]["행정규칙일련번호"] = "2100000232082"
    assert verify.entry_boundary_errors(document) == []
    entry["attachment_sha256"] = DIGEST
    assert "괄호" in verify.entry_boundary_errors(document)[0]


def test_revision_title_check_rejects_balanced_prefix_of_sibling_revision() -> None:
    short = _document([_entry("Ozanimod 경구제", "본문")])
    short["version"]["발령번호"] = "2024-55"
    long = _document([_entry("Ozanimod 경구제 (품명: 제포시아캡슐 0.92밀리그램 등)", "본문")])
    errors = verify.revision_title_errors([short, long])
    assert len(errors) == 1 and "2024-55" in errors[0] and "2026-176" in errors[0]
    assert verify.revision_title_errors([long, long]) == []
    short["entries"][0] = _entry("Ozanimod 경구제", "본문", class_no="219")
    assert verify.revision_title_errors([short, long]) == []


@pytest.mark.parametrize(("record", "field", "url", "allowed"), [
    ("entries", "hira_url", "mailto:review@example.invalid", False),
    ("entries", "hira_url", "https://www.hira.or.kr.example.invalid/", False),
    ("entries", "hira_url", "https://www.hira.or.kr/rc/", True),
    ("attachments", "hira_url", "http://www.hira.or.kr/", False),
    ("attachments", "hira_url", "https://user@www.hira.or.kr/", False),
    ("attachments", "hira_url", "//www.hira.or.kr/", False),
    ("attachments", "hira_url", "https://www.hira.or.kr/rc/", True),
    ("attachments", "source_url", "https://example.invalid/file", False),
    ("attachments", "source_url", "https://law.go.kr/file", True),
])
def test_validate_rechecks_normalized_links_despite_unchanged_fingerprint(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, record: str, field: str, url: str, allowed: bool, class_names_table: Path
) -> None:
    raw = tmp_path / "raw"
    version = raw / "version"
    version.mkdir(parents=True)
    normalized = tmp_path / "normalized"
    normalized.mkdir()
    attachment = _attachment(1, "notice")
    entry = dict(_entry("일부개정고시", "1. 기준", class_no=""), action="notice", class_header="")
    document = _document([entry], [attachment])
    source = b"test notice"
    (version / attachment["stored_name"]).write_bytes(source)
    size, sha256 = verify.digest(version / attachment["stored_name"])
    attachment.update(size=size, sha256=sha256)
    document["entries"][0]["attachment_sha256"] = sha256
    document["parser_version"] = documents.PARSER_VERSION
    attachment["selected"] = True
    manifest_attachment = {key: value for key, value in attachment.items()
                           if key not in {"parser_version", "parser_status", "selected"}}
    if allowed and record == "attachments":
        manifest_attachment[field] = url
    meta = {"schema_version": 1, "complete": True, "version": document["version"],
            "attachments": [manifest_attachment]}
    (version / "meta.json").write_text(json.dumps(meta), encoding="utf-8")
    (tmp_path / "versions.json").write_text(json.dumps([document["version"]]), encoding="utf-8")
    document["input_fingerprint"] = ingest._fingerprint(meta)
    document[record][0][field] = url
    (normalized / "notice.json").write_text(json.dumps(document), encoding="utf-8")
    monkeypatch.setattr(verify, "RAW", raw)
    monkeypatch.setattr(verify, "NORMALIZED", normalized)
    monkeypatch.setattr(verify, "validate_mfds_items", lambda: [])
    monkeypatch.setattr(verify, "extract_document", lambda *args, **kwargs: entry["body"])
    monkeypatch.setattr(verify, "DATA", class_names_table.parent)
    monkeypatch.setattr(ingest, "DB_PATH", tmp_path / "criteria.db")
    monkeypatch.setattr(verify, "DB_PATH", ingest.DB_PATH)
    ingest._rebuild_database([document])

    errors = verify.validate()
    if allowed:
        assert errors == []
    else:
        assert any("링크" in error and field in error for error in errors)


@pytest.fixture
def publication(tmp_path, monkeypatch, class_names_table):
    raw = tmp_path / "raw"
    normalized = tmp_path / "normalized"
    source = raw / "20260901_2026-176"
    source.mkdir(parents=True)
    normalized.mkdir()
    monkeypatch.setattr(verify, "RAW", raw)
    monkeypatch.setattr(verify, "DATA", tmp_path)
    monkeypatch.setattr(verify, "NORMALIZED", normalized)
    monkeypatch.setattr(verify, "validate_mfds_items", lambda: [])
    monkeypatch.setattr(verify, "extract_document", lambda *args, **kwargs: PUBLICATION_TEXT)
    monkeypatch.setattr(ingest, "DB_PATH", tmp_path / "criteria.db")
    monkeypatch.setattr(verify, "DB_PATH", tmp_path / "criteria.db")
    attachment = _attachment(1, "annex")
    payload = b"synthetic attachment"
    (source / attachment["stored_name"]).write_bytes(payload)
    attachment.update(size=len(payload), sha256=hashlib.sha256(payload).hexdigest(), selected=True)
    entry = dict(_entry("A 주사제 (품명: 예시주)", "1. 기준"), attachment_sha256=attachment["sha256"])
    document = _document([entry], [attachment])
    document["parser_version"] = documents.PARSER_VERSION
    manifest = {k: document[k] for k in ("schema_version", "complete", "version")}
    manifest["attachments"] = [
        {k: v for k, v in attachment.items() if k not in {"parser_version", "parser_status", "selected"}},
    ]
    document["input_fingerprint"] = ingest._fingerprint(manifest)
    normalized_path = normalized / (document["version"]["행정규칙일련번호"] + ".json")
    manifest_path = source / "meta.json"
    versions_path = tmp_path / "versions.json"
    manifest_path.write_text(json.dumps(manifest))
    versions_path.write_text(json.dumps([document["version"]]))
    normalized_path.write_text(json.dumps(document))
    ingest._rebuild_database([document])
    assert verify.validate() == []
    return document, normalized_path, manifest_path, versions_path


def test_publication_rejects_credentials_in_caution_text(publication, tmp_path, monkeypatch):
    path = tmp_path / "cautions.jsonl"
    monkeypatch.setattr(verify, "CAUTIONS_PATH", path)
    path.write_text(json.dumps({
        "item_seq": "1",
        "text": "자세한 내용은 https://example.test/?item=1&amp;%73erviceKey=fixture 참조",
        "doc_id": "",
        "observed_at": "2026-10-03T00:00:00Z",
    }, ensure_ascii=False) + "\n", encoding="utf-8")

    assert verify.validate() == [f"{path}:1: 저장 자료에 인증정보가 포함된 URL이 있습니다"]


def test_publication_reparses_selected_annex_with_zero_tables(publication, monkeypatch):
    _, _, manifest_path, _ = publication
    calls = []

    def extract(path, document_format, *, annex):
        calls.append((path, document_format, annex))
        return PUBLICATION_TEXT

    monkeypatch.setattr(verify, "extract_document", extract)
    assert verify.validate() == []
    assert calls == [(manifest_path.with_name("annex.hwpx"), "hwpx", True)]


def test_publication_rejects_notice_list_entry_missing_from_raw(publication):
    document, _, _, versions_path = publication
    extra = dict(document["version"], 행정규칙일련번호="2")
    versions_path.write_text(json.dumps([document["version"], extra]))
    assert [row["sequence"] for row in build_index([document])] == [document["version"]["행정규칙일련번호"]]
    assert any("고시 목록" in error and "2" in error for error in verify.validate())


def test_publication_rejects_notice_list_metadata_mismatch(publication):
    document, _, _, versions_path = publication
    versions_path.write_text(json.dumps([dict(document["version"], 발령번호="다른 번호")]))
    assert any("고시 목록" in error for error in verify.validate())


def test_publication_rejects_duplicate_normalized_serial(publication, monkeypatch):
    _, normalized_path, _, _ = publication
    normalized_path.with_name("duplicate.json").write_bytes(normalized_path.read_bytes())
    assert len(build_index(load_normalized(normalized_path.parent))) == 2
    assert any("일련번호가 중복" in error for error in verify.validate())


@pytest.mark.parametrize(("scope", "field", "value"), [
    ("document", "schema_version", 999),
    ("document", "parser_version", "invalid"),
    ("document", "input_fingerprint", "invalid"),
    ("attachment", "source_url", "https://www.law.go.kr/wrong"),
    ("attachment", "original_name", "wrong.hwpx"),
    ("attachment", "stored_name", "wrong.hwpx"),
    ("attachment", "role", "notice"),
    ("attachment", "format", "pdf"),
    ("attachment", "size", 1),
    ("attachment", "status", "failed"),
    ("attachment", "parser_status", "failed"),
    ("attachment", "parser_version", "invalid"),
    ("attachment", "selected", False),
])
def test_publication_rejects_changed_normalized_provenance(publication, scope, field, value):
    document, normalized_path, _, _ = publication
    target = document if scope == "document" else document["attachments"][0]
    target[field] = value
    normalized_path.write_text(json.dumps(document))
    if field == "original_name":
        assert build_index([document])[0]["source_name"] == value
    assert any("출처" in error for error in verify.validate())


def test_publication_rejects_duplicate_normalized_attachment_ordinal(publication):
    document, normalized_path, _, _ = publication
    document["attachments"].append(document["attachments"][0])
    normalized_path.write_text(json.dumps(document))
    assert any("첨부파일 순번이 중복" in error for error in verify.validate())


@pytest.mark.parametrize("field", ["시행일자", "발령일자"])
@pytest.mark.parametrize("value", ["<b>12345", "20260230"])
def test_notice_dates_are_validated_in_ingest_and_publication(publication, field, value):
    document, normalized_path, manifest_path, versions_path = publication
    manifest = json.loads(manifest_path.read_text())
    manifest["version"][field] = value
    document["version"] = manifest["version"]
    document["input_fingerprint"] = ingest._fingerprint(manifest)
    manifest_path.write_text(json.dumps(manifest))
    normalized_path.write_text(json.dumps(document))
    versions_path.write_text(json.dumps([document["version"]]))
    ingest._rebuild_database([document])
    assert any(field in error and "YYYYMMDD" in error for error in verify.validate())
    with pytest.raises(RuntimeError, match=field):
        ingest._validate_meta(manifest_path)


@pytest.mark.parametrize("field", ["body", "action", "title"])
def test_publication_rejects_normalized_entry_with_stale_database(publication, field):
    document, normalized_path, _, _ = publication
    document["entries"][0][field] = "Synthetic changed value"
    normalized_path.write_text(json.dumps(document))
    assert verify.validate()
    errors = verify.validate_database({normalized_path.stem: json.loads(normalized_path.read_text())})
    assert any("SQLite" in error and field in error for error in errors)
    assert all("Synthetic changed value" not in error for error in errors)


def test_publication_rejects_boolean_entry_attachment_ordinal(publication):
    document, normalized_path, _, _ = publication
    document["entries"][0]["attachment_ordinal"] = True
    normalized_path.write_text(json.dumps(document))
    assert any("항목의 첨부파일 순번" in error for error in verify.validate())


def test_database_check_rejects_empty_standalone_fts(built_database):
    database, normalized = built_database
    with sqlite3.connect(database) as con:
        con.execute("DROP TABLE fts")
        con.execute("CREATE VIRTUAL TABLE fts USING fts5(title, body)")
    assert any("FTS" in error for error in verify.validate_database(normalized))


def test_database_check_accepts_extra_space_between_fts_columns(built_database):
    database, normalized = built_database
    with sqlite3.connect(database) as con:
        con.execute("DROP TABLE fts")
        con.execute(ingest.FTS_TABLE_SQL.replace("title, body", "title,  body"))
        con.execute("INSERT INTO fts(fts) VALUES ('rebuild')")
        con.execute("INSERT INTO fts(fts, rank) VALUES ('integrity-check', 1)")
    assert verify.validate_database(normalized) == []


@pytest.mark.parametrize("columns", ['"title", [body]', "'title', `body`"])
def test_database_check_accepts_quoted_fts_columns(built_database, columns):
    database, normalized = built_database
    with sqlite3.connect(database) as con:
        con.execute("DROP TABLE fts")
        con.execute(ingest.FTS_TABLE_SQL.replace("title, body", columns))
        con.execute("INSERT INTO fts(fts) VALUES ('rebuild')")
        con.execute("INSERT INTO fts(fts, rank) VALUES ('integrity-check', 1)")
    assert verify.validate_database(normalized) == []


def test_database_check_rejects_different_fts_tokenizer_settings(built_database):
    database, normalized = built_database
    with sqlite3.connect(database) as con:
        con.execute("DROP TABLE fts")
        con.execute(ingest.FTS_TABLE_SQL.replace("remove_diacritics 2", "remove_diacritics 0"))
        con.execute("INSERT INTO fts(fts) VALUES ('rebuild')")
        con.execute("INSERT INTO fts(fts, rank) VALUES ('integrity-check', 1)")
    assert any("FTS 스키마" in error for error in verify.validate_database(normalized))


def test_database_check_rejects_extra_entry_using_another_version_attachment(built_database):
    database, normalized = built_database
    other = _document([])
    other["version"]["행정규칙일련번호"] = "2"
    normalized["2"] = other
    ingest._rebuild_database(list(normalized.values()))
    assert verify.validate_database(normalized) == []
    with sqlite3.connect(database) as con:
        con.execute("PRAGMA foreign_keys = ON")
        con.execute(
            "INSERT INTO entries(ver_id, attachment_id, action, class_no, class_header, title, norm_key, body, "
            "block_identity) SELECT e.ver_id, a.attachment_id, e.action, e.class_no, e.class_header, "
            "'Example', e.norm_key, 'Synthetic text', 'extra-entry' "
            "FROM entries e JOIN attachments a ON a.ver_id <> e.ver_id WHERE e.id = 1"
        )
        con.execute("INSERT INTO fts(fts) VALUES ('rebuild')")
        assert con.execute("PRAGMA foreign_key_check").fetchall() == []
    errors = verify.validate_database(normalized)
    assert any("SQLite 항목 3개" in error for error in errors)
    assert any("첨부파일의 고시" in error for error in errors)


def test_database_check_rejects_partially_missing_fts(built_database):
    database, normalized = built_database
    with sqlite3.connect(database) as con:
        con.execute("INSERT INTO fts(fts) VALUES ('delete-all')")
        con.execute("INSERT INTO fts(rowid, title, body) SELECT id, title, body FROM entries WHERE id = 1")
        assert con.execute("SELECT count(*) FROM fts WHERE fts MATCH 'Budesonide'").fetchone() == (0,)
    assert any("FTS" in error or "SQLite" in error for error in verify.validate_database(normalized))


@pytest.mark.parametrize(("field", "value"), [
    ("body", "Synthetic changed body"),
    ("action", "변경"),
    ("title", "Synthetic changed title"),
])
def test_database_check_compares_non_first_entry_even_with_matching_fts(built_database, field, value):
    database, normalized = built_database
    with sqlite3.connect(database) as con:
        con.execute(f"UPDATE entries SET {field} = ? WHERE id = 2", (value,))
        con.execute("INSERT INTO fts(fts) VALUES ('rebuild')")
    errors = verify.validate_database(normalized)
    assert len(errors) == 1 and field in errors[0]
    assert "Synthetic changed" not in errors[0]


def test_fts_accepts_same_identity_and_title_in_two_attachments(built_database):
    _, normalized = built_database
    document = next(iter(normalized.values()))
    document["attachments"].append(_attachment(2, "annex"))
    document["entries"].append(dict(document["entries"][0], attachment_ordinal=2))
    ingest._rebuild_database([document])
    assert verify.validate_database(normalized) == []


@pytest.mark.parametrize("field", ["item_name", "entp_name", "main_item_ingr", "permit_date"])
def test_mfds_verifies_fields_required_by_the_site(tmp_path, monkeypatch, field):
    items = tmp_path / "items"
    items.mkdir()
    merge_item({"ITEM_SEQ": "123", "ITEM_NAME": "Example", "EE_DOC_DATA": "Synthetic text"},
               items, "2026-12-04T00:00:00+00:00")
    path = items / "123.json"
    item = json.loads(path.read_text())
    del item[field]
    path.write_text(json.dumps(item))
    public = tmp_path / "public"
    with pytest.raises(KeyError, match=field):
        build_mfds_public(public, tuple(iter_mfds_records(items)))
    assert any(field in error for error in verify.validate_mfds_items(items))


@pytest.mark.parametrize("last_observed_at", ["t1", "2026-12-03T23:59:59Z"])
def test_mfds_rejects_invalid_or_reversed_observation_times(tmp_path, last_observed_at):
    merge_item({"ITEM_SEQ": "123", "ITEM_NAME": "Example", "EE_DOC_DATA": "Synthetic text"},
               tmp_path, "2026-12-04T00:00:00Z")
    path = tmp_path / "123.json"
    item = json.loads(path.read_text())
    item["revisions"][0]["last_observed_at"] = last_observed_at
    path.write_text(json.dumps(item))
    assert any("관찰 시각" in error for error in verify.validate_mfds_items(tmp_path))


@pytest.mark.parametrize(("path", "coordinates", "positions"), [
    ([2], [[0, 0]], [0]),
    ([2], [[0, 0]], [0, 1]),
    ([2], [[0, 0]], [0, True]),
    ([4, 0, 1, 0], [[0, 0]], [0, None]),
    ([2], [[0, 0], [0, 0]], [0, None]),
])
def test_verify_rejects_invalid_cell_positions(path, coordinates, positions):
    from drug_criteria.verify.tables import verify_line_cells

    attachment = {"ordinal": 1, "format": "hwpx", "cell_tables": [[path, coordinates]]}
    with pytest.raises(ValueError, match="정규화 본문의 표·셀 위치가 올바르지 않습니다"):
        verify_line_cells(attachment, [{"title": "예시", "body": "1. 기준\n2. 기준", "line_cells": positions}])


@pytest.mark.parametrize("role", ["notice", "comparison"])
def test_publication_rejects_swapped_body_lines_with_matching_database(publication, monkeypatch, role):
    document, normalized_path, manifest_path, _ = publication
    attachment = _attachment(2, role)
    payload = b"notice with two cells"
    manifest_path.with_name(attachment["stored_name"]).write_bytes(payload)
    attachment.update(size=len(payload), sha256=hashlib.sha256(payload).hexdigest(), selected=True)
    manifest = json.loads(manifest_path.read_bytes())
    manifest["attachments"].append({key: value for key, value in attachment.items()
                                    if key not in {"parser_version", "parser_status", "selected"}})
    manifest_path.write_text(json.dumps(manifest))
    document["input_fingerprint"] = ingest._fingerprint(manifest)

    source = "1. 첫 기준\n2. 다음 기준"
    extracted = documents.ExtractedText(source, [])
    extracted.cell_tables = [[[0], [[0, 0], [0, 1]]]]
    extracted.line_cells = [0, 1]
    monkeypatch.setattr(verify, "extract_document",
                        lambda *args, annex: PUBLICATION_TEXT if annex else extracted)
    document["attachments"].append(dict(attachment, cell_tables=extracted.cell_tables))
    entry = dict(_entry(attachment["original_name"], source, ordinal=2, class_no=""),
                 action=role, class_header="", line_cells=[0, 1], attachment_sha256=attachment["sha256"],
                 block_identity=f"__{role}__{attachment['sha256']}")
    document["entries"].append(entry)
    normalized_path.write_text(json.dumps(document))
    ingest._rebuild_database([document])
    assert verify.validate() == []

    entry["body"] = "2. 다음 기준\n1. 첫 기준"
    normalized_path.write_text(json.dumps(document))
    ingest._rebuild_database([document])
    assert any("원본 첨부의 본문·표·셀 위치가 정규화 자료와 다릅니다: 첨부 2, 본문 1행" in error
               for error in verify.validate())
