import json
import os
import re
import sys

import pytest

from drug_criteria.cli import search as command
from drug_criteria.search import indexes
from drug_criteria.search import local as search
from drug_criteria.contracts.criterion_codes import code_key, criterion_code_postings
from drug_criteria.site.presentation import search_report
from drug_criteria.site.urls import REPO_URL, SITE_URL
from drug_criteria.storage import search_records
from tests.site_test_support import ingest_search_documents
from tests.site_test_support import publish_search_indexes
from tests.site_test_support import search_db_document


@pytest.fixture(autouse=True)
def isolated_search_output(monkeypatch, tmp_path):
    monkeypatch.setattr(search_records, "PUBLIC", tmp_path / "public")


def criterion_record(key, effective_date, sequence, *, title="기준 항목", class_header="", action="변경",
                     notice_number="2025-1"):
    return {
        "key": key, "title": title, "body": f"{title} 본문", "action": action,
        "class_no": "219", "class_header": class_header,
        "effective_date": effective_date, "notice_number": notice_number, "sequence": sequence,
        "source_name": "별지.hwpx", "source_sha256": "a" * 64, "role": "", "ordinal": 1,
    }


def document_record(sequence, effective_date, role, ordinal, *, notice_number="2026-42"):
    name = f"{role}-{ordinal}.hwp"
    return {
        "key": f"__{role}__{ordinal}", "title": name, "body": f"{role} 본문", "action": role,
        "class_no": "", "class_header": "",
        "effective_date": effective_date, "notice_number": notice_number, "sequence": sequence,
        "source_name": name, "source_sha256": f"{ordinal:064d}", "role": role, "ordinal": ordinal,
    }


def test_highlight_escapes_html_before_marking():
    rendered = search_report.highlight("<script>약제</script>", ["약제"])
    assert "<script>" not in rendered
    assert "&lt;script&gt;" in rendered
    assert "<mark>약제</mark>" in rendered


@pytest.mark.parametrize(
    ("action", "label"),
    [
        ("변경", "변경"),
        ("notice", "고시문"),
        ("comparison", "변경대비표"),
        ("reason", "개정이유"),
        ("", "기준"),
    ],
)
def test_action_labels_are_korean(action, label):
    assert search_report.action_label(action) == label


def test_query_matches_effective_date_and_notice_number(tmp_path, monkeypatch):
    from drug_criteria.ingest import drug as ingest

    database = tmp_path / "criteria.db"
    monkeypatch.setattr(ingest, "DB_PATH", database)
    ingest._rebuild_database([search_db_document()])
    monkeypatch.setattr(search_records, "DB_PATH", database)

    for terms in (["2026-04-01"], ["20260401"], ["2026-92"], ["제2026-92호"], ["dapagliflozin"]):
        rows = search.query(terms)
        assert [row["title"] for row in rows] == ["Dapagliflozin 경구제"], terms
    assert search.query(["2026-05-01"]) == []
    assert search.query(["없는약제", "2026-04-01"]) == []


def test_own_notice_is_an_exact_code_without_a_text_citation():
    document = search_db_document()
    document["version"]["발령번호"] = "2026-159"
    rows = indexes.build_index([document])
    [row] = rows
    assert "2026-159" not in row["title"] + row["body"]
    postings = criterion_code_postings(json.loads(indexes.criteria_index_bytes(rows)))
    for phrase in ("2026-159", "고시 제2026-159호"):
        candidates = search.lookup_candidates(None, phrase, postings[code_key(phrase)])
        assert candidates.codes == (row["key"],)


@pytest.mark.parametrize("unavailable", ["missing", "wrong-sequence", "wrong-document", "invalid"])
def test_query_uses_full_database_body_when_an_index_is_unavailable(tmp_path, monkeypatch, unavailable):
    database = tmp_path / "criteria.db"
    public = tmp_path / "public"
    monkeypatch.setattr(search_records, "DB_PATH", database)
    monkeypatch.setattr(search_records, "PUBLIC", public)
    document = search_db_document()
    body = "가" * 50_001 + "섬유모세포배양을"
    document["entries"][0].update(title="변경대비표", body=body, class_no="", class_header="", action="comparison")
    document["attachments"][0]["role"] = "comparison"
    ingest_search_documents(monkeypatch, database, [document])
    publish_search_indexes(monkeypatch, tmp_path, [document])
    documents_index = public / "documents-index.json"
    if unavailable == "missing":
        documents_index.unlink()
    elif unavailable == "invalid":
        documents_index.write_text("{", encoding="utf-8")
    else:
        rows = json.loads(documents_index.read_text(encoding="utf-8"))
        field = "sequence" if unavailable == "wrong-sequence" else "ordinal"
        rows[0][field] = "stale-sequence" if unavailable == "wrong-sequence" else 2
        documents_index.write_text(json.dumps(rows), encoding="utf-8")

    assert not search_records.search_records().published
    (record,) = search.query(["섬유모세포배양을"])
    assert record["body"] == body


def test_search_snapshot_keeps_aliases_after_identical_rebuild_and_detects_corrected_date(tmp_path, monkeypatch):
    database = tmp_path / "criteria.db"
    monkeypatch.setattr(search_records, "DB_PATH", database)
    document = search_db_document()
    hira_document = search_db_document()
    hira_document["version"]["행정규칙일련번호"] = "hira-example"
    hira_document["attachments"][0]["hira_url"] = "https://www.hira.or.kr/"
    hira_document["entries"][0].update(block_identity="other", title="다른 약제")
    key = document["entries"][0]["block_identity"]
    names = {key: {"ingredient": "다파글리플로진", "brands": [("포시가정", "")]}}
    ingest_search_documents(monkeypatch, database, [document])
    publish_search_indexes(monkeypatch, tmp_path, [document], names, hira_documents=[hira_document])

    def assert_published_aliases():
        snapshot = search_records.search_records()
        assert snapshot.published
        rows = snapshot.records
        for term in ("다파글리플로진", "포시가"):
            assert [row["key"] for row in search.query([term], rows)] == [key]

    assert_published_aliases()
    ingest_search_documents(monkeypatch, database, [document])
    newer = max(path.stat().st_mtime_ns for path in search_records.PUBLIC.iterdir()) + 1_000_000_000
    os.utime(database, ns=(newer, newer))
    assert_published_aliases()

    document["version"]["시행일자"] = "20260402"
    ingest_search_documents(monkeypatch, database, [document])
    snapshot = search_records.search_records()
    assert not snapshot.published
    rows = snapshot.records
    assert [row["key"] for row in search.query(["2026-04-02"], rows)] == [key]
    assert search.query(["2026-04-01"], rows) == []


def test_search_warns_once_on_stderr_when_fingerprint_is_missing_or_stale(tmp_path, monkeypatch, capsys):
    database = tmp_path / "criteria.db"
    monkeypatch.setattr(search_records, "DB_PATH", database)
    monkeypatch.setattr(command, "DATA", tmp_path)
    monkeypatch.setattr(sys, "argv", ["search.py", "다포진정", "--no-open"])
    document = search_db_document()
    key = document["entries"][0]["block_identity"]
    ingest_search_documents(monkeypatch, database, [document])
    publish_search_indexes(monkeypatch, tmp_path, [document], {key: {"ingredient": "다파글리플로진", "brands": [("다포진정", "")]}})
    command.main()
    assert "급여기준 1개 · 개정 이력 1건" in capsys.readouterr().out

    fingerprint = database.with_name("site-build.json")
    fingerprint.unlink()
    command.main()
    missing = capsys.readouterr()
    fingerprint.write_text("{}", encoding="utf-8")
    command.main()
    stale = capsys.readouterr()

    assert missing == stale
    assert missing.out.startswith("검색 출처: SQLite 검색 DB\n")
    assert missing.err.splitlines() == [
        "경고: 게시 색인과 검색 DB의 일치를 확인할 수 없어 제품명 별칭과 추가 기준 이력을 검색에 포함하지 않습니다. "
        "`python build_site.py`를 실행하세요."
    ]
    for index in search_records.PUBLIC.glob("*-index.json"):
        index.unlink()
    command.main()
    assert capsys.readouterr() == (missing.out, "")


def test_search_warns_to_ingest_before_rebuilding_for_unpaired_inputs(tmp_path, monkeypatch, capsys):
    database = tmp_path / "criteria.db"
    monkeypatch.setattr(search_records, "DB_PATH", database)
    document = search_db_document()
    ingest_search_documents(monkeypatch, database, [document])
    publish_search_indexes(monkeypatch, tmp_path, [document])
    capsys.readouterr()

    document["entries"][0]["class_header"] = "[219] 새 분류명"
    normalized = tmp_path / "normalized" / "9000000000001.json"
    normalized.write_text(json.dumps(document), encoding="utf-8")
    publish_search_indexes(monkeypatch, tmp_path, [document])
    assert not database.with_name("site-build.json").exists()
    capsys.readouterr()

    monkeypatch.setattr(command, "DATA", tmp_path)
    monkeypatch.setattr(sys, "argv", ["search.py", "분류명", "--no-open"])
    command.main()
    assert capsys.readouterr().err.splitlines() == [
        "경고: 게시 색인과 검색 DB의 일치를 확인할 수 없어 제품명 별칭과 추가 기준 이력을 검색에 포함하지 않습니다. "
        "`python ingest.py` 실행 후 `python build_site.py`를 실행하세요."
    ]


@pytest.mark.parametrize("failure", ["corrupt", "unreadable"])
def test_search_uses_published_indexes_with_one_warning_if_database_fails(tmp_path, monkeypatch, capsys, failure):
    database = tmp_path / "criteria.db"
    monkeypatch.setattr(search_records, "DB_PATH", database)
    monkeypatch.setattr(command, "DATA", tmp_path)
    monkeypatch.setattr(sys, "argv", ["search.py", "포시가", "--no-open"])
    document = search_db_document()
    key = document["entries"][0]["block_identity"]
    ingest_search_documents(monkeypatch, database, [document])
    publish_search_indexes(monkeypatch, tmp_path, [document], {key: {"ingredient": "다파글리플로진", "brands": [("포시가정", "")]}})
    capsys.readouterr()
    if failure == "corrupt":
        database.write_bytes(b"invalid database")
    else:
        def cannot_read(path):
            raise PermissionError(path)

        monkeypatch.setattr(search_records, "file_sha256", cannot_read)

    command.main()

    output = capsys.readouterr()
    assert output.err == "경고: 검색 DB를 읽을 수 없어 게시 색인을 사용합니다.\n"
    assert output.out.startswith("검색 출처: 게시 색인\n")
    assert "급여기준 1개 · 개정 이력 1건" in output.out
    assert (tmp_path / "report_포시가.html").is_file()


@pytest.mark.parametrize("database_state", ["matching", "missing", "different-body"])
def test_report_restores_legacy_truncated_document_or_shows_web_omission_notice(tmp_path, monkeypatch, database_state):
    from drug_criteria.ingest import drug as ingest

    database = tmp_path / "criteria.db"
    monkeypatch.setattr(ingest, "DB_PATH", database)
    monkeypatch.setattr(search_records, "DB_PATH", database)
    document = search_db_document()
    document["version"]["발령번호"] = "2019-21"
    body = "가" * 50_001 + "섬유모세포배양을"
    entry = document["entries"][0]
    entry.update(title="변경대비표", body=body, class_no="", class_header="", action="comparison")
    document["attachments"][0]["role"] = "comparison"
    if database_state == "matching":
        ingest_search_documents(monkeypatch, database, [document])
    build_index = indexes.build_index

    def legacy_index(*args, **kwargs):
        rows = build_index(*args, **kwargs)
        return [{**row, "body": row["body"][:50_000], "truncated": True} for row in rows]

    monkeypatch.setattr(indexes, "build_index", legacy_index)
    publish_search_indexes(monkeypatch, tmp_path, [document])
    if database_state == "different-body":
        entry["body"] = "나" + body
        ingest._rebuild_database([document])

    terms = ["고시 제2019-21호"]
    snapshot = search_records.search_records()
    records = snapshot.records
    if database_state == "different-body":
        assert not snapshot.published
        records, _ = search_records.read_published_indexes()
    else:
        assert snapshot.published
    matches = search.query(terms, records)
    assert len(matches) == 1 and matches[0]["truncated"]
    report = search_report.build_html_report(terms, search_records.restore_truncated_bodies(matches))
    omission = "[검색 색인에는 본문 일부만 표시됩니다. 전체 내용은 DB에서 확인하세요.]"
    if database_state == "matching":
        assert f"<pre>{body}</pre>" in report
        assert omission not in report
    else:
        assert f"<pre>{matches[0]['body']}\n\n{omission}</pre>" in report
        assert "섬유모세포배양을" not in report


@pytest.mark.parametrize(("filename", "role"), [
    ("documents-index.json", ""), ("documents-index.json", "unknown"), ("search-index.json", "notice"),
])
def test_invalid_index_role_falls_back_to_database(tmp_path, monkeypatch, filename, role):
    database = tmp_path / "criteria.db"
    monkeypatch.setattr(search_records, "DB_PATH", database)
    document = search_db_document()
    document["entries"].append({
        **document["entries"][0], "class_no": "", "class_header": "", "title": "별지.hwpx",
        "action": "annex", "block_identity": "__annex__",
    })
    ingest_search_documents(monkeypatch, database, [document])
    publish_search_indexes(monkeypatch, tmp_path, [document])
    path = search_records.PUBLIC / filename
    rows = json.loads(path.read_text(encoding="utf-8"))
    rows[0]["role"] = role
    path.write_text(json.dumps(rows), encoding="utf-8")

    assert search_records.read_published_indexes() is None
    snapshot = search_records.search_records()
    records = snapshot.records
    assert not snapshot.published
    assert {record["role"] for record in records} == {"", "annex"}


def test_search_help_is_korean(monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["search.py", "--help"])
    with pytest.raises(SystemExit) as error:
        command.main()

    assert error.value.code == 0
    captured = capsys.readouterr()
    assert captured.err == ""
    assert captured.out.startswith("사용법: search.py")
    assert "위치 인수:" in captured.out
    assert "선택 인수:" in captured.out
    assert re.search(r"-h, --help\s+도움말을 표시하고 종료", captured.out)
    assert "positional arguments" not in captured.out
    assert "show this help message and exit" not in captured.out


def test_query_reports_missing_database(tmp_path, monkeypatch):
    monkeypatch.setattr(search_records, "DB_PATH", tmp_path / "missing.db")
    with pytest.raises(RuntimeError, match="검색 DB가 없습니다"):
        search.query(["test"])


def test_criterion_groups_and_items_are_newest_first():
    records = [
        criterion_record("a", "20240101", "2024-1", title="옛 제목"),
        criterion_record("a", "20260301", "2026-42", title="새 제목"),
        criterion_record("a", "20250101", "2025-1"),
        criterion_record("b", "20250701", "2025-73"),
    ]
    groups = search.group_criteria(records)

    assert [items[0]["key"] for items in groups] == ["a", "b"]
    assert [record["effective_date"] for record in groups[0]] == ["20260301", "20250101", "20240101"]


def test_criterion_ties_break_by_sequence_desc():
    records = [
        criterion_record("a", "20260301", "2026-10"),
        criterion_record("a", "20260301", "2026-42"),
        criterion_record("b", "20260301", "2026-42"),
        criterion_record("b", "20260301", "2026-99"),
    ]
    groups = search.group_criteria(records)

    assert [record["sequence"] for record in groups[0]] == ["2026-99", "2026-42"]
    assert [record["sequence"] for record in groups[1]] == ["2026-42", "2026-10"]
    assert [items[0]["sequence"] for items in groups] == ["2026-99", "2026-42"]


def test_criterion_heading_comes_from_newest_item():
    records = [
        criterion_record("a", "20240101", "2024-1", title="옛 제목", class_header="옛 머리글"),
        criterion_record("a", "20260301", "2026-42", title="새 제목", class_header="새 머리글"),
    ]
    (items,) = search.group_criteria(records)

    assert items[0]["title"] == "새 제목"
    assert items[0]["class_header"] == "새 머리글"


def test_documents_group_by_sequence_with_revision_header():
    records = [
        document_record("2025-73", "20250701", "notice", 1, notice_number="2025-73"),
        document_record("2026-42", "20260301", "reason", 2),
        document_record("2026-42", "20260301", "notice", 1),
    ]
    groups = search.group_documents(records)

    assert [items[0]["sequence"] for items in groups] == ["2026-42", "2025-73"]
    assert all({record["sequence"] for record in items} == {items[0]["sequence"]} for items in groups)
    head = groups[0][0]
    assert search_report.revision_header(head["effective_date"], head["notice_number"]) == "2026-03-01 시행 · 고시 제2026-42호"


def test_document_cards_order_by_role_rank_then_ordinal():
    records = [
        document_record("2026-42", "20260301", "other", 1),
        document_record("2026-42", "20260301", "notice", 3),
        document_record("2026-42", "20260301", "qa", 1),
        document_record("2026-42", "20260301", "reason", 2),
        document_record("2026-42", "20260301", "reason", 1),
        document_record("2026-42", "20260301", "comparison", 4),
    ]
    (items,) = search.group_documents(records)

    assert [(record["role"], record["ordinal"]) for record in items] == [
        ("notice", 3), ("reason", 1), ("reason", 2), ("comparison", 4), ("qa", 1), ("other", 1),
    ]
    assert [search.role_rank(role) for role in search.ROLE_ORDER] == list(range(len(search.ROLE_ORDER)))
    assert search.role_rank("unknown") > search.role_rank("other")


def test_cli_report_orders_newest_first_with_footer():
    records = [
        criterion_record("a", "20240101", "2024-1", title="옛 제목"),
        criterion_record("a", "20260301", "2026-42", title="새 제목"),
        document_record("2025-73", "20250701", "notice", 1, notice_number="2025-73"),
        document_record("2026-42", "20260301", "reason", 2),
    ]
    report = search_report.build_html_report(["다파"], records)

    assert REPO_URL in report
    assert "데이터 수집·검증 과정 보기" in report
    assert "최근 갱신" not in report
    dated = search_report.build_html_report(["다파"], records, ("20260729", "2026-159"))
    assert "최근 갱신: 2026-07-29" in dated
    assert f'<form action="{SITE_URL}" method="get">' in report
    assert "최신 데이터에서 검색" in report
    assert search_report.notice_url("2026-42") in report
    assert "국가법령정보센터 원문 보기" in report
    assert "비공식" not in report
    assert report.index("새 제목") < report.index("옛 제목")
    assert "2026-03-01 시행 · 고시 제2026-42호" in report
    assert "관련 고시문 및 첨부자료 2건" in report


def test_cli_query_follows_web_substring_contract(tmp_path, monkeypatch):
    from drug_criteria.ingest import drug as ingest

    document = search_db_document()
    document["entries"][0]["body"] = "다파글리플로진을 투여할 때 급여 기준 본문"
    database = tmp_path / "criteria.db"
    monkeypatch.setattr(ingest, "DB_PATH", database)
    ingest._rebuild_database([document])
    monkeypatch.setattr(search_records, "DB_PATH", database)

    for terms in (["dapa"], ["DAPAGLIFLOZIN"], ["다파글리플로진"], ["[219] 기타"], ["고시 제2026-92호"]):
        assert [row["title"] for row in search.query(terms)] == ["Dapagliflozin 경구제"], terms
    assert search.query(["없는말"]) == []
    assert search.query([""]) == []
    assert search.query(["없는말", "dapa"]) == []
    assert len(search.query(["  DAPAGLIFLOZIN ", "\t경구제"])) == 1


def test_cli_haystack_covers_notice_search_fields():
    record = criterion_record("a", "20260401", "2026-92", title="Dapagliflozin 경구제", class_header="[219] 기타",
                              notice_number="2026-92")
    for terms in (["DAPA"], ["[219]", "기타"], ["2026-04-01"], ["20260401"], ["고시", "제2026-92호"]):
        assert search.matches(record, search.search_phrase(terms))
    assert not search.matches(record, search.search_phrase(["없는말", "DAPA"]))
    assert not search.matches(record, search.search_phrase(["경구제", "[219]"]))
