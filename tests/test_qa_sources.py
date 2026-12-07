import hashlib
import json

import pytest

from drug_criteria.ingest import drug
from drug_criteria.search.indexes import build_index
from drug_criteria.storage import search_records
from drug_criteria.sources.hira.qa import popup_attachments
from drug_criteria.sources.law import mohw
from drug_criteria.sources.law.mohw import board_files, board_url, find_notice
from drug_criteria.verify.db import validate_database
from drug_criteria.storage.qa_sources import load_qa_reviews, qa_attachment, update_qa_pending, validate_public_qa, with_qa_attachments


VERSION = {"행정규칙일련번호": "42", "발령번호": "2026-24", "발령일자": "20260129",
           "시행일자": "20260201", "행정규칙명": "약제 급여기준"}


def test_ministry_matches_number_and_effective_date():
    def get(address):
        if "act=list" in address:
            return '<span class="current">페이지 <strong>1</strong>/<b>1</b></span>'.encode() + "".join(
                f'<tr><td data-label="발령번호">제{number}호</td><td><a href="/board.es?'
                f'bid=0026&amp;list_no={post}">고시</a></td></tr>'
                for post, number in ((10, "2026-240"), (11, "2026-24"), (12, "2026-24"))
            ).encode()
        post = "12" if "list_no=12" in address else "11"
        return (f'<li><strong>발령번호</strong><span>제2026-24호</span></li>'
                f'<li><strong>제.개정일</strong><span>2026-01-29</span></li>'
                f'<div class="contents">이 고시는 2026년 2월 {1 if post == "12" else 2}일부터 시행한다.</div>'
                f'<div class="file"><a href="/boardDownload.es?bid=0026&amp;list_no={post}&amp;seq=4" '
                'title="질의응답.hwpx">다운로드</a></div>').encode()

    post, address, html = find_notice(VERSION, get)
    assert post == "12" and address == board_url(list_no="12", act="view")
    assert list(board_files(html.decode(), post)) == [4]
    with pytest.raises(ValueError, match="0건"):
        find_notice({**VERSION, "시행일자": "20260203"}, get)
    with pytest.raises(ValueError, match="식별자"):
        board_files(html.decode(), "11")


def test_ministry_search_matches_zero_padded_number():
    def get(address):
        rows = '<span class="current">페이지 <strong>1</strong>/<b>1</b></span>'
        if "2026-024" in address:
            rows += ('<tr><td data-label="발령번호">제2026-024호</td><td>'
                     '<a href="/board.es?bid=0026&amp;list_no=12">고시</a></td></tr>')
        return rows.encode()

    assert mohw.search_posts("2026-24", get) == ["12"]


def test_ministry_date_discrepancy_requires_matching_notice_body(tmp_path, monkeypatch):
    board = ('<strong>제.개정일</strong><span>2026-02-01</span>'
             '<div class="contents">이 고시는 2026년 2월 1일부터 시행한다.</div><div class="file">')
    text = ('보건복지부 고시 제2026-24호\n2026년 2월 1일 보 건 복 지 부 장 관\n'
            '부칙 이 고시는 2월 1일부터 시행한다.')
    monkeypatch.setattr(mohw, "_notice_texts", lambda *args: iter([text]))
    monkeypatch.setattr(mohw, "_attachment_path", lambda folder, item: folder / item["stored_name"])
    monkeypatch.setattr(mohw, "extract_document", lambda path, *args, **kwargs: path.read_text())
    law = {"attachments": [{"stored_name": "notice.hwp", "role": "notice", "format": "hwp"}]}
    original = tmp_path / "notice.hwp"
    original.write_text(text + "\n다른 개정문")
    assert not mohw._notice_matches(VERSION, board, "12", None, (tmp_path, law))
    original.write_text(text)
    assert mohw._notice_matches(VERSION, board, "12", None, (tmp_path, law))
    assert not mohw._notice_matches({**VERSION, "시행일자": "20260202"}, board, "12", None, (tmp_path, law))


def test_ministry_reviewed_post_requires_correct_attached_notice(monkeypatch):
    version = {**VERSION, "발령번호": "2025-224"}
    board = ('<strong>발령번호</strong><span>제2024-224호</span>'
             '<strong>제.개정일</strong><span>2026-01-29</span>'
             '<div class="contents">이 고시는 2026년 2월 1일부터 시행한다.</div><div class="file">')
    monkeypatch.setattr(mohw, "search_posts", lambda number, get: [])
    text = ('보건복지부 고시 제2025-224호\n2026년 1월 29일 보건복지부장관\n'
            '부칙 이 고시는 2026년 2월 1일부터 시행한다.')
    monkeypatch.setattr(mohw, "_notice_texts", lambda *args: iter([text]))
    assert find_notice(version, lambda address: board.encode())[0] == "1488365"

    monkeypatch.setattr(mohw, "_notice_texts", lambda *args: iter([text.replace("2025-224", "2024-224")]))
    with pytest.raises(ValueError, match="0건"):
        find_notice(version, lambda address: board.encode())


def test_hira_popup_download_uses_only_official_attachment_path():
    html = """
        <a onclick="Header.goDown1('/share/intranet/simsabank/paystd/2021/03/17/1/RV20210317123','질의응답.hwp')">
        <a onclick="Header.goDown1('/other/path','파일.hwp')">
    """
    [file] = list(popup_attachments(html))
    assert file["ordinal"] == "1"
    assert file["url"].startswith("https://www.hira.or.kr/download.do?src=")


def test_reviewed_pdf_uses_existing_qa_path_and_revocation_blocks_stale_output(tmp_path, monkeypatch):
    content = b"%PDF- test"
    row = {"sequence": "42", "ordinal": 1004, "publisher": "mohw.go.kr",
           "source_page": board_url(list_no="12", act="view"),
           "source_url": "https://www.mohw.go.kr/boardDownload.es?bid=0026&list_no=12&seq=4",
           "source_ordinal": 4, "original_name": "질의응답.pdf", "size": len(content),
           "sha256": hashlib.sha256(content).hexdigest(), "license": "kogl-1",
           "evidence": "첨부에 표시된 공공누리 제1유형", "published_year": "2026"}
    review = tmp_path / "qa_publication.json"
    review.write_text(json.dumps([row]), encoding="utf-8")
    base = {"version": VERSION, "attachments": []}
    assert with_qa_attachments(base, {}) == base
    meta = with_qa_attachments(base, load_qa_reviews(tmp_path))
    (tmp_path / qa_attachment(row)["stored_name"]).write_bytes(content)
    monkeypatch.setattr(drug, "NORMALIZED", tmp_path / "normalized")
    monkeypatch.setattr(drug, "extract_document", lambda *args, **kwargs: "질문과 답변")
    document, _ = drug._prepare_version(tmp_path, meta, qa_records=[])
    validate_public_qa(tmp_path, [document])
    [result] = build_index([document])
    assert (result["role"], result["body"]) == ("qa", "질문과 답변")
    assert result["source_page"] == row["source_page"]
    assert "공공누리 제1유형" in result["attribution"]

    db = tmp_path / "criteria.db"
    monkeypatch.setattr(drug, "DB_PATH", db)
    monkeypatch.setattr(search_records, "DB_PATH", db)
    drug._rebuild_database([document])
    assert validate_database({"42": document}, db) == []
    [stored] = search_records.read_database()
    assert stored["attribution"] == result["attribution"]
    assert stored["source_page"] == result["source_page"]

    review.write_text(json.dumps([{**row, "license": "kogl-4"}]), encoding="utf-8")
    with pytest.raises(ValueError, match="이용 근거"):
        load_qa_reviews(tmp_path)
    review.write_text("[]", encoding="utf-8")
    with pytest.raises(ValueError, match="게시|일치"):
        validate_public_qa(tmp_path, [document])


def test_collect_ministry_post_before_publication_review(tmp_path):
    html = (
        '<article class="board_view"><h2 class="title">요양급여 세부사항</h2>'
        '<strong>제.개정일</strong><span>2021-10-12</span>'
        '<strong>발령번호</strong><span>제2021-257호</span>'
        '<div class="contents">시행일 : 발령일로부터</div><div class="file">'
        '<a href="/boardDownload.es?bid=0026&amp;list_no=368144&amp;seq=1" '
        'title="질의응답.txt">다운로드</a></div></article>'
    ).encode()

    def get(address):
        assert address == board_url(list_no="368144", act="view")
        return html

    result = mohw.collect(None, tmp_path, post="368144", get=get)
    assert result["version"] == {
        "행정규칙일련번호": "mohw-368144", "행정규칙명": "요양급여 세부사항",
        "발령번호": "2021-257", "발령일자": "20211012", "시행일자": "20211012",
    }
    assert result["attachments"][0]["ordinal"] == 1
    assert result["attachments"][0]["status"] == "unsupported"
    with pytest.raises(ValueError, match="숫자"):
        mohw.collect(None, tmp_path, post="../368144", get=get)


def test_pending_candidates_survive_empty_run_and_match_reviewed_digest(tmp_path):
    path = tmp_path / "qa_pending.json"
    source_url = "https://www.mohw.go.kr/boardDownload.es?bid=0026&list_no=12&seq=4"
    old = {"source_url": source_url, "sha256": "a" * 64}
    new = {**old, "sha256": "b" * 64}

    update_qa_pending(tmp_path, [old, new, new], set())
    original = path.read_bytes()
    assert json.loads(original) == [old, new]
    update_qa_pending(tmp_path, [], set())
    assert path.read_bytes() == original
    update_qa_pending(tmp_path, [], {(source_url, old["sha256"])})
    assert json.loads(path.read_bytes()) == [new]
