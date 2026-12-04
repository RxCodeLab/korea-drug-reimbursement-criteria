import json
from copy import deepcopy
from hashlib import sha256

import pytest

from drug_criteria.ingest import drug as ingest
from drug_criteria.parsing.criteria_annex import parse_annex_entries
from drug_criteria.parsing.documents import ExtractedText, PositionedTable, extract_document
from drug_criteria.parsing.shared_qa import attachment_records, plan_blocks
from drug_criteria.storage.shared_qa import load_records
from drug_criteria.contracts.table_text import llm_view
from drug_criteria.verify.tables import _verify_table_attachment


HEADING = "공통 질의응답"
BLOCK = f"{HEADING}\n질문 1\n답변: 인정\n사유: 근거"
OWNER = "Example 주사제 (품명: 제품A)"
RECIPIENT = "Sample 주사제 (품명: 제품B)"
ANNEX = f"[변경]\n[218] 동맥경화용제\n[218] {RECIPIENT}\n수신 본문\n[218] {OWNER}\n원본 본문\n{BLOCK}"
ATTACHMENT = {"ordinal": 2, "sha256": "a" * 64, "role": "annex", "stored_name": "별지.hwpx", "format": "hwpx"}
RECORD = {"notice_number": "2026-1", "attachment_ordinal": 2, "attachment_sha256": "a" * 64,
          "owner_title": OWNER, "heading": HEADING, "block_sha256": sha256(BLOCK.encode()).hexdigest(),
          "recipient_titles": [RECIPIENT], "table_indices": []}


@pytest.mark.parametrize(("text", "attachment", "records", "warning", "copied"), [
    (ANNEX, ATTACHMENT, [RECORD], "", True),
    (ANNEX.replace("인정", "제한"), ATTACHMENT, [RECORD], "블록의 SHA-256", False),
    (ANNEX, {**ATTACHMENT, "sha256": "b" * 64}, [RECORD], "미확정 질의응답", False),
    (f"{ANNEX}\n{HEADING}", ATTACHMENT, [RECORD], "제목이 정확히 한 번", False),
    (f"{ANNEX}\n[218] Other 주사제 (품명: 제품C)\n{HEADING}\n다른 답변", ATTACHMENT, [RECORD],
     "미확정 질의응답", True),
    (ANNEX.replace(RECIPIENT, "다른 주사제"), ATTACHMENT, [RECORD], "수신 기준", False),
    (ANNEX, ATTACHMENT, [], "미확정 질의응답", False),
    (f"{ANNEX}\n[별지 1]\n참고자료\n" + "참고 문서에 포함된 별도의 설명입니다. " * 20, ATTACHMENT, [RECORD], "", True),
    (f"{ANNEX}\n[별지 1]\n참고자료\n" + "참고 문서에 포함된 별도의 설명입니다.\n" * 20, ATTACHMENT,
     [{**RECORD, "recipient_titles": ["[별지 1] 참고자료"]}], "수신 기준", False),
])
def test_shared_qa_confirmation(tmp_path, text, attachment, records, warning, copied):
    matches = attachment_records(records, "2026-1", attachment)
    if attachment["sha256"] != ATTACHMENT["sha256"]:
        assert not matches
    entries, stored, _, _ = parse_annex_entries(text, attachment, matches)
    original, _, _, _ = parse_annex_entries(text, attachment)
    assert any("shared_qa" in entry for entry in entries) == copied
    if not copied:
        assert entries == original
    warnings = []
    _verify_table_attachment(tmp_path, attachment, stored, entries, extract=lambda *args, **kwargs: text,
                             qa_records=matches, qa_warnings=warnings, notice="2026-1")
    if warning:
        assert all(f"2026-1호 첨부 2 (별지.hwpx) 「{HEADING}」" in message for message in warnings)
        assert sum(warning in message for message in warnings) == 1
        if "제목이 정확히 한 번" in warning:
            assert sum("미확정 질의응답" in message for message in warnings) == 1
    else:
        assert not warnings


def test_unconfirmed_table_cell_warns():
    table = {"index": 1, "cells": [{"row": 0, "col": 0, "text": "별도 질의응답"}]}
    text = ExtractedText("기준 본문", [PositionedTable(end=0, table=table)])
    warnings = []
    plan_blocks(text, (), (), {}, {}, "2026-1", ATTACHMENT, warnings)
    [warning] = warnings
    assert "「별도 질의응답」: 미확정 질의응답" in warning


def test_same_heading_in_unconfirmed_cell_warns():
    source = f"{ANNEX}\n[218] Other 주사제 (품명: 제품C)\n다른 본문"
    table = {"index": 0, "cells": [{"row": 0, "col": 0, "text": HEADING}]}
    line = source.count("\n")
    text = ExtractedText(source, [PositionedTable(end=line + 1, table=table, start=line)])
    entries, _, _, warnings = parse_annex_entries(text, ATTACHMENT, [RECORD], inspect=True)
    assert any("shared_qa" in entry for entry in entries)
    [warning] = warnings
    assert f"「{HEADING}」: 미확정 질의응답" in warning


def test_records_do_not_apply_when_notice_or_attachment_is_absent():
    assert not attachment_records([RECORD], "2026-2", ATTACHMENT)
    assert not attachment_records([RECORD], "2026-1", {**ATTACHMENT, "ordinal": 3})
    assert not attachment_records([RECORD], "2026-1", {**ATTACHMENT, "role": "qa"})


@pytest.fixture(scope="module")
def real_annex(tmp_path_factory):
    record, = load_records()
    manifest = next(ingest.RAW.glob(f"*_{record['notice_number']}/meta.json"))
    meta = ingest._validate_meta(manifest)
    attachment = next(item for item in meta["attachments"] if item["ordinal"] == record["attachment_ordinal"])
    matches = attachment_records([record], meta["version"]["발령번호"], attachment)
    text = extract_document(manifest.parent / attachment["stored_name"], attachment["format"], annex=True)
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(ingest, "NORMALIZED", tmp_path_factory.mktemp("shared-qa"))
        document = ingest._parse_version(manifest.parent, meta)
    stored = next(item for item in document["attachments"] if item["ordinal"] == attachment["ordinal"])
    entries = [entry for entry in document["entries"] if entry["attachment_ordinal"] == attachment["ordinal"]]
    return manifest.parent, attachment, stored, entries, text, matches


def test_real_shared_qa(real_annex):
    directory, attachment, stored, entries, text, matches = real_annex
    [record] = matches
    [recipient] = [entry for entry in entries if "shared_qa" in entry]
    assert recipient["title"] in record["recipient_titles"]
    [block] = recipient["shared_qa"]
    assert block["table_indices"] == record["table_indices"]
    assert len(recipient["body"][block["start"]:].splitlines()) == 42
    for entry in (recipient, next(item for item in entries if item["title"] == record["owner_title"])):
        tables = [table for table in entry["tables"] if table["index"] in block["table_indices"]]
        assert len(tables) == 3
        for index, table in enumerate(tables):
            view = table["view"]
            heading = f"{record['heading']} > 질문 {index}" if index else record["heading"]
            assert view["heading"] == heading
            assert entry["body"][view["start"]:view["end"]] == llm_view(table, entry["title"], heading)
            if index:
                after = entry["body"][view["end"]:].lstrip()
                assert after.startswith("답변:") and "사유:" in after.split("[표]", 1)[0]
    warnings = []
    _verify_table_attachment(directory, attachment, stored, entries, extract=lambda *args, **kwargs: text,
                             qa_records=matches, qa_warnings=warnings, notice=record["notice_number"])
    assert not warnings


@pytest.mark.parametrize(("indices", "warning"), [
    ([5, 6, 99], "표 99번을 하나로 특정할 수 없습니다"),
    ([4, 5, 6, 7], "표 4번이 원본 기준 본문에 삽입되지 않았습니다"),
    ([5, 7, 6], "본문 표 목록 또는 순서"),
    ([5, 6], "본문 표 목록 또는 순서"),
])
def test_shared_qa_rejects_incorrect_tables(real_annex, indices, warning):
    _, attachment, _, _, text, matches = real_annex
    entries, _, _, warnings = parse_annex_entries(text, attachment, [{**matches[0], "table_indices": indices}], inspect=True)
    assert any(warning in message for message in warnings)
    assert entries == parse_annex_entries(text, attachment)[0]


@pytest.mark.parametrize("mutation", ["answer", "reorder", "table_order", "unnamed", "remove", "character",
                                     "drop_cells", "shift_cells", "range", "title", "source_title",
                                     "path", "inline", "table_indices", "unbacked"])
def test_exact_shared_qa_validation(real_annex, mutation):
    directory, attachment, stored, entries, text, matches = real_annex
    entries = deepcopy(entries)
    [recipient] = [entry for entry in entries if "shared_qa" in entry]
    [block] = recipient["shared_qa"]
    other = next(entry for entry in entries if entry["title"] not in (recipient["title"], matches[0]["owner_title"]))
    view = recipient["tables"][-1]["view"]
    if mutation == "answer":
        lines = recipient["body"].splitlines()
        lines.pop(next(i for i, line in enumerate(lines) if line.lstrip().startswith("답변:")))
        recipient["body"] = "\n".join(lines)
    elif mutation == "reorder":
        prefix, lines = recipient["body"][:block["start"]], recipient["body"][block["start"]:].split("\n")
        lines[-2:] = reversed(lines[-2:])
        recipient["body"] = prefix + "\n".join(lines)
    elif mutation == "table_order":
        recipient["tables"][-2:] = reversed(recipient["tables"][-2:])
    elif mutation == "unnamed":
        other.update({key: deepcopy(recipient[key]) for key in ("shared_qa", "tables", "body", "source_body", "line_cells")})
    elif mutation == "remove":
        entries = parse_annex_entries(text, attachment)[0]
    elif mutation == "character":
        recipient["source_body"] = recipient["source_body"][:-1] + "가"
    elif mutation == "drop_cells":
        recipient.pop("line_cells")
    elif mutation == "shift_cells":
        cells = recipient["line_cells"]
        recipient["line_cells"] = cells[1:] + cells[:1]
        assert recipient["line_cells"] != cells
    elif mutation == "range":
        view["end"] -= 1
    elif mutation == "title":
        start = view["start"]
        recipient["body"] = recipient["body"][:start + 4] + "가" + recipient["body"][start + 5:]
    elif mutation == "source_title":
        view["source_title"] += "가"
    elif mutation == "path":
        view["heading"] += "가"
    elif mutation == "inline":
        view["inline"] = 1
    elif mutation == "table_indices":
        block["table_indices"].reverse()
    else:
        other["shared_qa"] = [deepcopy(block)]
    with pytest.raises(ValueError):
        _verify_table_attachment(directory, attachment, stored, entries, extract=lambda *args, **kwargs: text,
                                 qa_records=matches)


@pytest.mark.parametrize(("content", "error"), [
    ("[", "확정 목록을 읽을 수 없습니다"),
    (json.dumps([{key: value for key, value in RECORD.items() if key != "block_sha256"}]),
     "올바른 block_sha256 값이 필요합니다"),
    (json.dumps([{key: value for key, value in RECORD.items() if key != "table_indices"}]),
     "올바른 table_indices 값이 필요합니다"),
    (json.dumps([RECORD, {**RECORD, "owner_title": "다른 원본"}]), "고시·첨부·제목이 같은 확정 기록"),
    (json.dumps([RECORD, {**RECORD, "heading": "다른 제목"}]), "같은 블록을 같은 수신 기준"),
    (json.dumps([RECORD, {**RECORD, "heading": "다른 제목", "block_sha256": "b" * 64}]), "확정 블록이 겹칩니다"),
    (json.dumps([{**RECORD, "table_indices": None}]), "올바른 table_indices 값이 필요합니다"),
])
def test_invalid_shared_qa_list(tmp_path, content, error):
    path = tmp_path / "shared_qa_blocks.json"
    path.write_text(content)
    with pytest.raises(ValueError, match=error):
        load_records(path)


def test_shared_qa_accepts_the_first_table_index(tmp_path):
    path = tmp_path / "shared_qa_blocks.json"
    record = {**RECORD, "table_indices": [0]}
    path.write_text(json.dumps([record]))
    assert load_records(path) == [record]


@pytest.mark.parametrize("structural, page", [
    (ANNEX.replace(HEADING, "공통 질의 응답"), ANNEX),
    (ANNEX, ANNEX.replace(HEADING, "공통 질의 응답")),
    (ANNEX, ANNEX + "\n" + HEADING),
])
def test_confirmed_heading_must_be_unique_in_both_extractions(structural, page):
    text = ExtractedText(structural, [], page_text=page)
    entries, _, _, warnings = parse_annex_entries(text, ATTACHMENT, [RECORD], inspect=True)
    assert entries == parse_annex_entries(text, ATTACHMENT)[0]
    assert any("제목이 정확히 한 번씩" in message for message in warnings)
    assert sum("미확정 질의응답" in message for message in warnings) == 1
    _, _, _, warnings = parse_annex_entries(text, ATTACHMENT, inspect=True)
    assert len(warnings) == 1 and "미확정 질의응답" in warnings[0]
