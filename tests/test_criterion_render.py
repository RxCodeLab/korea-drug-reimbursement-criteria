import hashlib
import json
import re
import shutil
import sqlite3
from collections import Counter
from html import unescape
from pathlib import Path
from zipfile import ZipFile

import pytest

from drug_criteria.cli.ingest import prepare_hira
from drug_criteria.cli.build_site import publish
from drug_criteria.storage.criteria_db import with_ingested_wraps
from drug_criteria.ingest import drug as ingest
from drug_criteria.search import local as search
from drug_criteria.storage import search_records
from drug_criteria.infra.common import atomic_json, file_sha256
from drug_criteria.storage.normalized import NORMALIZED, load_normalized
from drug_criteria.ingest.paragraphs import with_source_paragraphs
from drug_criteria.contracts.criterion_text import criterion_text, criterion_wraps, verified_manual_wraps
from drug_criteria.ingest import paragraphs
from drug_criteria.parsing.outline import entry_trees, parse, render_markdown, render_text, walk_nodes
from drug_criteria.ingest.outline_export import _reflow_outline, export
from drug_criteria.site.data import annex_documents, criteria_groups
from drug_criteria.search.indexes import build_index, criteria_index_bytes, document_index_bytes
from drug_criteria.site.criterion import criteria_page
from drug_criteria.site.presentation.body import criterion_body_html
from drug_criteria.contracts.table_records import view_ranges


@pytest.mark.parametrize("hira", [False, True])
def test_criterion_prose_emphasizes_only_source_clause_markers(hira):
    body = ("1. 적용 기준\r\n  가. 급여대상: 1)~2) 중 하나\r\n\r\n"
            "   1) STS score > 8%\n     가) 기존 조건 & 각주\n  나. 별도 산정\n"
            "3.5 mg 투여\n* 각주에 있는 1) 참조")
    markup, has_sections = criterion_body_html({"body": body}, hira, "revision-1")
    assert has_sections
    assert re.findall(r'<span class="notice-clause">(.*?)</span>', markup) == ["1.", "가.", "나."]
    assert re.findall(r'<span class="notice-subclause">(.*?)</span>', markup) == ["1)", "가)"]
    assert unescape(re.sub(r"<[^>]+>", "", markup))[1:] == body


def load_criterion(sequence, title):
    path = Path(__file__).resolve().parents[1] / "data" / "normalized" / f"{sequence}.json"
    document = json.loads(path.read_text(encoding="utf-8"))
    entry = next(entry for entry in document["entries"] if entry["title"].startswith(title))
    attachment = next(item for item in document["attachments"] if item["ordinal"] == entry["attachment_ordinal"])
    return document, entry, attachment


def test_marstacimab_reflows_for_pages_search_and_markdown():
    document, entry, attachment = load_criterion("2100000288752", "Marstacimab")
    original = entry["body"]
    rendered = criterion_text(entry, attachment)
    body = rendered["body"]
    assert rendered["source_body"] == body
    assert "활성도가 1% 미만" in body
    assert "중증출혈 병력이 확인된" in body
    assert "경우, 8인자제제에 대한" in body
    assert "출혈예방 시)의 경우 각 8인자제제" in body
    assert "출혈예방 시)의 경우 각 9인자제제" in body
    assert "이상)\n\n  가. 투여대상\n    1)" in body
    assert "\n    * ABR" in body
    assert original == entry["body"]
    assert original.count("\n\n") == body.count("\n\n")

    record = next(group[0] for group in criteria_groups([document]) if group[0]["title"] == entry["title"])
    html, _ = criterion_body_html(record, False, "revision-1", record["title"])
    assert "활성도가 1% 미만" in html
    assert "고시 원문 표" not in html
    index = build_index([document])
    for phrase in ("활성도가 1% 미만", "중증출혈 병력이 확인된"):
        assert not search.matches(entry | {"effective_date": "20261201", "notice_number": "2026-242"}, phrase)
        assert any(row["key"] == entry["block_identity"] for row in search.query([phrase], index))

    tree = next(tree for item, tree in entry_trees(document) if item is entry)
    _reflow_outline(tree, criterion_wraps(entry, attachment))
    assert "중증출혈 병력이 확인된" in render_markdown(tree)
    assert render_text(tree) == original


def test_golimumab_box_reflows_search_prose_with_the_original_table_and_llm_text():
    document, entry, attachment = load_criterion("2100000288752", "Golimumab")
    original = entry["source_body"]
    assert "Bath 강직성 척추염의 질병\n활동 지수" in original
    rendered = criterion_text(entry, attachment)
    for phrase in ("Bath 강직성 척추염", "방사선학적 기준", "적어도 4 이상인 경우"):
        assert phrase in rendered["source_body"]
    for original_table, table in zip(view_ranges(entry["tables"]), view_ranges(rendered["tables"]), strict=True):
        assert table["cells"] == original_table["cells"]
        view = table["view"]
        if "Bath 강직성 척추염" in table["cells"][0]["text"]:
            box = rendered["source_body"][view["source_start"]:view["source_end"]]
            assert "Bath 강직성 척추염의 질병 활동 지수" in box
            assert "적어도 4 이상인 경우\n" in box
            assert "Bath 강직성 척추염" in rendered["body"][view["start"]:view["end"]]
    tree = next(tree for item, tree in entry_trees(document) if item is entry)
    assert "Bath 강직성 척추염" in render_markdown(tree)


@pytest.mark.parametrize("row_count", [1, 2])
def test_table_source_reflow_stops_at_cell_and_paragraph_boundaries(row_count):
    source = "[표]\n첫 문\n단이다\n새 문단\n다음 셀 문장\n계속된다"
    source += "\n첫 문\n단이다\n새 문단\n다음 셀 문장\n계속된다" * (row_count - 1)
    body = "[표] 원본\n형태: 목록표"
    table = {
        "index": 0, "shape": "record",
        "cells": [
            {"row": 0, "col": 0, "isHeader": False, "text": "첫 문단이다\n새 문단"},
            {"row": 0, "col": 1, "isHeader": False, "text": "다음 셀 문장 계속된다"},
        ],
        "view": {"inline": True, "start": 0, "end": len(body), "source_start": 0, "source_end": len(source)},
    }
    entry = {"class_no": "142", "body": body, "source_body": source, "tables": [table]}
    rendered = criterion_text(entry, {}, wraps={})
    assert rendered["source_body"] == "[표]" + "\n첫 문단이다\n새 문단\n다음 셀 문장 계속된다" * row_count
    assert rendered["body"] == body
    assert rendered["tables"][0]["cells"] == table["cells"]
    assert rendered["tables"][0]["view"]["source_end"] == len(rendered["source_body"])


def test_aflibercept_page_break_keeps_both_lines_in_the_owned_body_cell():
    _, entry, attachment = load_criterion("2100000238406", "Aflibercept")
    assert entry["line_cells"][0] == entry["line_cells"][1] == 361
    assert criterion_wraps(entry, attachment)[1] == " "
    assert "요양급여를 인정하며" in criterion_text(entry, attachment)["body"]


def test_revision_shows_the_historical_title_before_omitting_its_wrapper():
    previous, _, _ = load_criterion("2100000191556", "Aztreonam")
    documents = [document for document in load_normalized() if any(
        entry["block_identity"] == "[612]aztreonam주사제" for entry in document["entries"]
    )]
    revisions = next(group for group in criteria_groups(documents)
                     if group[0]["identity"] == "[612]aztreonam주사제")
    page = criteria_page(revisions[0], revisions, "/criteria/aztreonam.html")
    notice = previous["version"]["발령번호"]
    revision = page.split(f' data-notice="{notice}"', 1)[1].split("</article>", 1)[0]
    assert '<p class="revision-title">Aztreonam 주사제 (품명: 메작탐주사 등)</p>' in revision
    assert "고시 원문 표" not in revision
    assert "세부인정기준 및 방법" in revision


def test_reflows_prose_in_cells_without_layout_and_preserves_real_list_markers():
    _, entry, attachment = load_criterion("2100000213326", "Onasemnogene")
    assert criterion_wraps(entry, attachment)[92] == ""
    assert "만족하였더라도" in criterion_text(entry, attachment)["body"]
    _, entry, attachment = load_criterion("2100000288752", "당뇨병용제")
    assert criterion_wraps(entry, attachment)[209] == ""
    assert "GLP-1수용체작용제)을 인정" in criterion_text(entry, attachment)["body"]


@pytest.mark.parametrize("raw_change", ["missing", "hash mismatch"])
def test_build_and_outline_use_ingested_wraps_after_attachment_changes(tmp_path, monkeypatch, raw_change, site_class_names):
    raw = tmp_path / "raw"
    raw.mkdir()
    version_dir = raw / "20230101_2022-312"
    version_dir.mkdir()
    path = version_dir / "source.hwpx"
    with ZipFile(path, "w") as archive:
        archive.writestr("Contents/section0.xml",
                         "<sec><p><run><t>환자 군의 5%였습니다.</t></run></p>"
                         "<p><run><t>이러한 NICE의 언급을 검토했습니다.</t></run></p></sec>")
    attachment = {"ordinal": 1, "stored_name": path.name, "format": "hwpx",
                  "size": path.stat().st_size, "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
                  "original_name": path.name, "source_url": "https://www.law.go.kr/",
                  "role": "annex", "parser_status": "complete", "parser_version": "test"}
    entry = {"class_no": "218", "attachment_ordinal": 1,
             "attachment_sha256": attachment["sha256"],
             "title": "Alirocumab 주사제", "action": "신설", "class_header": "[218] 동맥경화용제",
             "block_identity": "[218]alirocumab주사제",
             "body": "환자\n군의 5%였습니다.\n이러한 NICE의 언급을 검토했습니다.",
             "line_cells": [None, None, None]}
    document = {"complete": True,
                "version": {"시행일자": "20230101", "발령일자": "20221230", "발령번호": "2022-312",
                            "행정규칙일련번호": "1", "행정규칙명": "약제"},
                "attachments": [attachment], "entries": [entry]}
    derived = with_source_paragraphs(document, raw)
    assert criterion_wraps(entry, derived["attachments"][0]) == {1: " "}
    assert criterion_wraps(entry, attachment) == {}
    assert "source_paragraphs" not in document["attachments"][0]

    normalized, database, public = (tmp_path / name for name in ("normalized", "criteria.db", "public"))
    monkeypatch.setattr(ingest, "NORMALIZED", normalized)
    monkeypatch.setattr(ingest, "DB_PATH", database)
    monkeypatch.setattr(ingest, "DATA", tmp_path)
    monkeypatch.setattr(ingest, "RAW", raw)
    monkeypatch.setattr(search_records, "DB_PATH", database)

    def parse_notices():
        ingest._write_version(document)
        return [document]

    monkeypatch.setattr(ingest, "parse_notices", parse_notices)
    ingest.ingest(prepare_hira=prepare_hira)
    publish(tmp_path, public)
    index_path = public / "search-index.json"
    original = index_path.read_bytes()
    outline = tmp_path / "outline"
    assert export(normalized, outline) == (1, 1)
    original_outline = {file.name: file.read_bytes() for file in outline.iterdir()}
    if raw_change == "missing":
        path.unlink()
    else:
        contents = path.read_bytes()
        path.write_bytes(contents[:-1] + bytes([contents[-1] ^ 1]))
    publish(tmp_path, public)
    assert export(normalized, outline) == (1, 1)
    assert {file.name: file.read_bytes() for file in outline.iterdir()} == original_outline

    assert index_path.read_bytes() == original
    index = json.loads(original)
    phrase = "환자 군의 5%"
    assert phrase in (outline / "1.md").read_text(encoding="utf-8")
    assert search.query([phrase], index)[0]["body"] == search.query([phrase], search_records.read_database())[0]["body"]
    assert "5%였습니다.\n이러한 NICE" in index[0]["body"]
    (detail,) = (public / "criteria").glob("*.html")
    assert phrase in detail.read_text(encoding="utf-8")
    stamp = json.loads((tmp_path / "site-build.json").read_bytes())
    assert stamp["index_sha256"]["search-index.json"] == hashlib.sha256(original).hexdigest()
    assert stamp["db_sha256"] == hashlib.sha256(database.read_bytes()).hexdigest()
    run = tmp_path / "ingest-run.json"
    fingerprint = json.loads(run.read_bytes())
    rejected = tmp_path / "rejected-outline"
    run.unlink()
    with pytest.raises(RuntimeError, match="python ingest.py"):
        export(normalized, rejected)
    with pytest.raises(RuntimeError, match="첨부 문단을 확인할 수 없습니다"):
        publish(tmp_path, public)
    assert index_path.read_bytes() == original

    atomic_json(run, {**fingerprint, "normalized_sha256": "stale"})
    with pytest.raises(RuntimeError, match="python ingest.py"):
        export(normalized, rejected)
    assert not rejected.exists()

    with sqlite3.connect(database) as con:
        con.execute("ALTER TABLE entries DROP COLUMN criterion_wraps")
    atomic_json(run, {**fingerprint, "db_sha256": file_sha256(database)})
    with pytest.raises(RuntimeError, match="python ingest.py") as failure:
        publish(tmp_path, public)
    assert failure.value.__cause__ is None
    with pytest.raises(type(failure.value), match="python ingest.py"):
        export(normalized, rejected)
    assert not rejected.exists()
    assert index_path.read_bytes() == original


@pytest.mark.parametrize("raw_change", ["missing", "hash mismatch"])
def test_ingest_rejects_attachment_fault_during_wrap_derivation(tmp_path, monkeypatch, raw_change):
    sequence = "2100000217567"
    version = "20230101_2022-312"
    raw = tmp_path / "raw"
    version_dir = raw / version
    shutil.copytree(ingest.RAW / version, version_dir)
    normalized = tmp_path / "normalized"
    normalized.mkdir()
    source = normalized / f"{sequence}.json"
    shutil.copyfile(NORMALIZED / source.name, source)
    database = tmp_path / "criteria.db"
    monkeypatch.setattr(ingest, "DATA", tmp_path)
    monkeypatch.setattr(ingest, "RAW", raw)
    monkeypatch.setattr(ingest, "NORMALIZED", normalized)
    monkeypatch.setattr(ingest, "DB_PATH", database)

    ingest.ingest(prepare_hira=prepare_hira)
    original_db = database.read_bytes()
    original_source = source.read_bytes()
    document = json.loads(original_source)
    entry = next(item for item in document["entries"] if item["title"].startswith("Alirocumab"))
    attachment = next(item for item in document["attachments"] if item["ordinal"] == entry["attachment_ordinal"])
    path = version_dir / attachment["stored_name"]
    contents = path.read_bytes()
    held = path.with_suffix(".held")

    def source_with_fault(document, raw):
        path.rename(held)
        try:
            if raw_change == "hash mismatch":
                path.write_bytes(contents[:-1] + bytes([contents[-1] ^ 1]))
            return with_source_paragraphs(document, raw)
        finally:
            held.replace(path)

    with monkeypatch.context() as patch:
        patch.setattr(ingest, "with_source_paragraphs", source_with_fault)
        with pytest.raises(RuntimeError, match=r"고시 2022-312의 첨부 문단을 확인할 수 없습니다.*python ingest.py"):
            ingest.ingest(prepare_hira=prepare_hira)

    assert not (tmp_path / "ingest-run.json").exists()
    assert database.read_bytes() == original_db
    assert source.read_bytes() == original_source
    assert path.read_bytes() == contents
    ingest.ingest(prepare_hira=prepare_hira)
    assert export(normalized, tmp_path / "outline") == (1, len(document["entries"]))
    assert "환자 군의 5%" in (tmp_path / "outline" / f"{sequence}.md").read_text(encoding="utf-8")


def test_ingest_uses_verified_attachment_after_path_is_replaced(tmp_path, monkeypatch):
    document, _, attachment = load_criterion("2100000217567", "Alirocumab")
    raw = tmp_path / "raw"
    version_dir = raw / "20230101_2022-312"
    shutil.copytree(ingest.RAW / version_dir.name, version_dir)
    path = version_dir / attachment["stored_name"]
    original = path.read_bytes()
    replacement = next(version_dir.glob("001_*.hwpx")).read_bytes()
    database = tmp_path / "criteria.db"
    read_paragraphs = paragraphs.source_paragraph_text

    def swap_before_extraction(source, *args, **kwargs):
        if source != path:
            return read_paragraphs(source, *args, **kwargs)
        swapped = path.with_suffix(".swap")
        swapped.write_bytes(replacement)
        swapped.replace(path)
        return read_paragraphs(source, *args, **kwargs)

    monkeypatch.setattr(paragraphs, "source_paragraph_text", swap_before_extraction)
    monkeypatch.setattr(ingest, "RAW", raw)
    monkeypatch.setattr(ingest, "DB_PATH", database)
    ingest._rebuild_database([document])

    assert path.read_bytes() == replacement != original
    with sqlite3.connect(database) as con:
        assert con.execute("""
            SELECT count(*) FROM entries
            WHERE class_no = '218' AND instr(search_body, '환자 군의 5%') > 0
        """).fetchone() == (2,)


@pytest.mark.parametrize("sequence", ["2100000201700", "2100000217567"])
def test_alirocumab_reflows_when_neighboring_lines_disambiguate_spacing(sequence):
    _, entry, attachment = load_criterion(sequence, "Alirocumab")
    assert criterion_wraps(entry, attachment)[26] == " "
    assert "반응이 불충분한 경우 (LDL-C 수치가" in criterion_text(entry, attachment)["body"]
    lines = entry["body"].split("\n")
    pair = {**entry, "body": "\n".join(lines[25:27]), "line_cells": entry["line_cells"][25:27]}
    assert criterion_wraps(pair, attachment) == {}


def test_dapagliflozin_reflows_only_a_wrap_inside_source_paragraph():
    _, entry, attachment = load_criterion("2100000260902", "Dapagliflozin")
    original = entry["body"]
    assert criterion_text(entry, attachment)["body"] == original
    left, right = "안정적인 용량(stable", "dose)으로 투여 중인 경우"
    line = next(index for index, text in enumerate(original.split("\n")) if left in text)
    wrapped = {**entry, "body": original.replace(left + " " + right, left + "\n" + right),
               "line_cells": [*entry["line_cells"][:line], entry["line_cells"][line], *entry["line_cells"][line:]]}
    assert wrapped["body"] != original
    assert criterion_text(wrapped, attachment)["body"] == original


def test_cli_search_finds_former_wrap_with_only_sqlite(tmp_path, monkeypatch):
    document, entry, _ = load_criterion("2100000288752", "Marstacimab")
    database = tmp_path / "criteria.db"
    monkeypatch.setattr(ingest, "DB_PATH", database)
    monkeypatch.setattr(search_records, "DB_PATH", database)
    monkeypatch.setattr(search_records, "PUBLIC", tmp_path / "public")
    ingest._rebuild_database([document])
    for phrase in ("활성도가 1% 미만", "중증출혈 병력이 확인된"):
        record = next(row for row in search.query([phrase]) if row["key"] == entry["block_identity"])
        assert phrase in record["body"]


def test_published_and_sqlite_search_bodies_match_across_corpus(tmp_path, monkeypatch):
    documents = load_normalized()
    assert documents
    database = tmp_path / "criteria.db"
    monkeypatch.setattr(ingest, "DB_PATH", database)
    monkeypatch.setattr(search_records, "DB_PATH", database)
    monkeypatch.setattr(ingest, "RAW", NORMALIZED.parent / "raw")
    ingest._rebuild_database(documents)
    index = build_index(with_ingested_wraps(documents, database))
    (tmp_path / "search-index.json").write_bytes(criteria_index_bytes(index))
    (tmp_path / "documents-index.json").write_bytes(document_index_bytes(index))
    criteria = json.loads((tmp_path / "search-index.json").read_bytes())
    notices = json.loads((tmp_path / "documents-index.json").read_bytes())
    rows = search_records.read_database()

    def criteria_bodies(records):
        return Counter((row["sequence"], row["key"], row["action"], row["title"], row["source_name"], row["body"])
                       for row in records)

    def notice_bodies(records):
        return Counter((row["sequence"], row["role"], row["ordinal"], row["title"], row["body"])
                       for row in records)

    assert criteria_bodies(criteria) == criteria_bodies(row for row in rows if not row["role"])
    assert notice_bodies(notices) == notice_bodies(row for row in rows if row["role"])
    phrase = "Effectiveness and persistence of acitretin"
    sequence = "2100000238406"
    for records in (notices, rows):
        hits = [row for row in search.query([phrase], records) if row["sequence"] == sequence]
        assert len(hits) == 1 and hits[0]["body"].index(phrase) >= 50_000
    with sqlite3.connect(database) as con:
        assert Counter(con.execute("SELECT title, body FROM fts")) == Counter(
            (row["title"], row["body"]) for row in rows
        )
        assert con.execute("""
            SELECT count(*) FROM fts JOIN entries e ON fts.rowid = e.id JOIN versions v USING (ver_id)
            WHERE fts MATCH ? AND v.일련번호 = ? AND e.class_no = ''
        """, (f'"{phrase}"', sequence)).fetchone() == (1,)
        for phrase in ('"활성도가 1% 미만"', '"중증출혈 병력이 확인된"'):
            assert con.execute("SELECT count(*) FROM fts WHERE fts MATCH ? AND title LIKE 'Marstacimab%'",
                               (phrase,)).fetchone() == (1,)


def test_nested_criteria_tables_keep_their_content_when_wrapper_is_hidden():
    document, entry, _ = load_criterion("2100000275148", "Nusinersen")
    record = next(group[0] for group in criteria_groups([document]) if group[0]["title"] == entry["title"])
    html, _ = criterion_body_html(record, False, "revision-1", record["title"])
    assert "세부인정기준 및 방법" in html
    assert "고시 원문 표" not in html
    assert html.count('class="notice-table"') == len(view_ranges(entry["tables"])) == 2
    assert "CHOP-INTEND" in html
    assert "운동기능 평가도구별 개선의 정의" in html


def test_preserves_lists_blank_lines_and_ambiguous_wraps_and_relocates_table():
    body = "앞 문\n단\n\n가. 기준\n1) 기준\n가) 기준\n① 기준\n○ 기준\n- 기준\n• 기준\n※ 기준\n* 기준\n참고\n사항\n\n[표]\n표 내용\n\n뒤 문\n단"
    source = body.replace("[표]\n표 내용", "열\n값")
    cell = {"row": 0, "col": 0, "text": "앞 문단\n\n가. 기준 1) 기준 가) 기준 ① 기준 ○ 기준 - 기준 • 기준 ※ 기준 * 기준\n참고 사항\n참고\n사항\n뒤 문단"}
    start = body.index("[표]")
    table = {"index": 1, "cells": [], "view": {"inline": True, "start": start, "end": start + len("[표]\n표 내용"),
                                             "source_start": start, "source_end": start + len("열\n값")}}
    cell["nested"] = [table]
    entry = {"class_no": "339", "body": body, "source_body": source,
             "line_cells": [0]*len(body.split("\n")), "tables": [{"index": 0, "layout": True, "cells": [cell]}]}
    attachment = {"cell_tables": [[[0], [[0, 0]]]]}
    assert criterion_wraps(entry, attachment) == {1: "", 19: ""}
    rendered = criterion_text(entry, attachment)
    view = view_ranges(rendered["tables"])[0]["view"]
    assert rendered["body"] == body.replace("문\n단", "문단")
    assert rendered["source_body"] == source.replace("문\n단", "문단")
    assert rendered["body"][view["start"]:view["end"]] == "[표]\n표 내용"
    assert rendered["source_body"][view["source_start"]:view["source_end"]] == "열\n값"


def test_annex_page_reflows_prose_and_preserves_nested_field_labels_and_checkboxes():
    document, entry, _ = load_criterion("2100000212524", "[별지 3] 다제내성결핵")
    raw = NORMALIZED.parent / "raw"
    if not raw.is_dir():
        pytest.skip("원본 첨부 디렉터리가 필요합니다")
    prepared = with_source_paragraphs({**document, "entries": [entry]}, raw)
    annex = annex_documents([prepared])[0]["entries"][0]
    source = annex.get("source_body", annex["body"])
    assert "사전심사를 거쳐" in source
    assert "사전심사를 거쳐" in annex["body"]
    assert "Phenotype\nDST" in annex["body"]
    lines = [line.strip() for line in annex["body"].splitlines()]
    assert any(left.endswith("□ 모름") and right == "환자 사망사유" for left, right in zip(lines, lines[1:]))
    search_entry, = build_index([prepared])
    assert search_entry["body"] == source


def test_manual_wraps_require_an_explicit_break_inside_one_source_paragraph():
    candidates = [(1, "Hemoglo", "binuria"), (2, "Linagliptin,", "Ertugliflozin"),
                  (3, "Beta-2", "Agonist"), (4, "첫문단", "다음문단")]
    paragraphs = ["Hemoglo\nbinuria", "Linagliptin, \nErtugliflozin", "Beta-2\nAgonist", "첫 문단", "다음 문단"]
    assert verified_manual_wraps(candidates, paragraphs) == {1: "", 2: " ", 3: " "}


def test_outline_reflows_adjacent_joins_in_reverse_order():
    tree = parse("설명 첫 구절\n둘째 구절\n셋째 구절")
    _reflow_outline(tree, {2: " ", 1: " "})

    joined = "설명 첫 구절 둘째 구절 셋째 구절"
    assert joined in render_markdown(tree)
    assert [node["llm_lines"] for node in walk_nodes(tree)] == [[joined], [], []]


def test_shape_wraps_require_matching_source_paragraphs(tmp_path):
    raw = tmp_path / "raw"
    directory = raw / "20240401_2024-55"
    directory.mkdir(parents=True)
    path = directory / "shape.hwpx"
    with ZipFile(path, "w") as archive:
        archive.writestr("Contents/section0.xml", """
            <sec><p><run><rect><drawText><subList>
            <p><run><t>작성 안내를 확인하고 필요한 정보를 기입</t></run></p>
            <p><run><t>사유를 기입<lineBreak/>확인 후 제출</t></run></p>
            </subList></drawText></rect></run></p></sec>
        """)
    attachment = {"ordinal": 3, "format": "hwpx", "stored_name": path.name,
                  "sha256": file_sha256(path), "size": path.stat().st_size}
    entry = {"attachment_ordinal": 3, "action": "annex", "block_identity": "annex",
             "body": "작성 안내를 확인하고\n필요한 정보를 기입\n사유를 기입\n확인 후 제출",
             "line_cells": [-2, -2, -2, -2]}
    document = {"version": {"시행일자": "20240401", "발령번호": "2024-55", "행정규칙일련번호": "1"},
                "attachments": [attachment], "entries": [entry]}

    (prepared,) = with_source_paragraphs(document, raw)["attachments"]
    assert criterion_wraps(entry, prepared) == {1: " "}
