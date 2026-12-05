from drug_criteria.cli.ingest import main as run_ingest
import json
import subprocess

import pytest
from pathlib import Path

from drug_criteria.cli import build_site
from drug_criteria.contracts.site_series import hira_attribution
from drug_criteria.verify.series import series_document
from drug_criteria.ingest import drug as ingest
from drug_criteria.search import local as search


@pytest.mark.parametrize("body_mode", (False, True))
def test_cli_and_browser_criteria_search_share_phrase_results(tmp_path, monkeypatch, capsys, site_class_names, body_mode):
    normalized = tmp_path / "normalized"
    normalized.mkdir()
    database = tmp_path / "criteria.db"
    public = tmp_path / ("preview" if body_mode else "public")
    monkeypatch.setattr(ingest, "DATA", tmp_path)
    monkeypatch.setattr(ingest, "DB_PATH", database)
    monkeypatch.setattr(ingest, "NORMALIZED", normalized)
    monkeypatch.setattr(search, "DB_PATH", database)
    monkeypatch.setattr(search, "DATA", tmp_path)
    monkeypatch.setattr(search, "PUBLIC", public)
    documents = []
    cases = [
        ("alpha", "Dapagliflozin\t경구제", "급여 기준", "20250101"),
        ("alpha", "이전 고시의 성분명", "Dapagliflozin\n   경구제", "20240101"),
        ("beta", "Dapagliflozin\t경구제", "급여 기준", "20250101"),
        ("alias", "Dapagliflozin 경구제 (품명: 포시가정)", "변경 이력", "20250101"),
        ("recent", "최근 항목", "Dapagliflozin\n경구제  포시가정", "20260101"),
        ("split", "Dapagliflozin", "경구제", "20260101"),
        ("empagliflozin", "Empagliflozin", "급여 기준", "20260801"),
        ("dapagliflozin", "Dapagliflozin", "급여 기준", "20250701"),
        ("aflibercept", "Aflibercept", "당뇨병성 황반부종", "20261101"),
        ("ranibizumab", "Ranibizumab", "당뇨병성 황반부종", "20261101"),
        ("diabetes", "당뇨병용제", "급여 기준", "20240101"),
        ("number", "기타 약제", "고시번호 396", "20261201"),
        ("antithrombotic", "경구용 항혈전제", "허가사항 범위 내에서 급여를 인정함.\n위험인자: 당뇨병", "20261001"),
        ("empty", "분류명 없음", "당뇨병", "20260901"),
        ("hypertension", "고혈압약제", "1. 동반질환 및 합병증이 없는 고혈압\n환자에게 투여하는 혈압강하제는 허가사항 범위 내에서 급여를 인정함.", "20230101"),
        ("hypertension-drug", "혈압약 성분", "급여 기준", "20260101"),
        ("hypertension-other", "다른 약제", "동반질환 및 합병증이 없는 고혈압 환자에게 투여하는 혈압강하제는 허가사항 범위 내에서 급여를 인정함.", "20270101"),
        ("cancer", "암환자 약제의 범위 및 비용부담", (
            "1. 약제의 범위\n○ 가. 항암요법제 사용 관련\n"
            "○ 245 부신호르몬제, 313 비타민B제（비타민B1, 396 당뇨병용제는 제외）, 392 해독제, "
            "399 따로 분류되지 않는 대사성 의약품 421\n항악성종양제, 429 기타의 종양치료제, "
            "431 방사성\n의약품, 항암면역요법제\n나. 항구토제 사용 관련\n○ 235최토제·진토제\n"
            "다. 암성통증치료제 사용 관련\n○ 117 정신신경용제\n2. 비용부담\n○ 218 동맥경화용제"
        ), "20250101"),
        ("cancer-drug", "항암 성분", "급여 기준", "20240101"),
        ("tumor-drug", "종양 약제 성분", "급여 기준", "20240101"),
        ("mental-drug", "루라시돈", "급여 기준", "20240101"),
        ("mental-other", "다른 약제의 기준", "정신신경용제", "20260101"),
        ("later-class", "지질강하 성분", "급여 기준", "20240101"),
        ("cancer-other", "다른 약제의 원칙", "1. 투여 기준\n○ 421 항악성종양제, 429 기타의 종양치료제, 245 부신호르몬제, 392 해독제, 235 최토제·진토제, 431 방사성 의약품", "20260101"),
    ]
    headers = {
        "empagliflozin": ("396", "[396] 당뇨병용제"),
        "dapagliflozin": ("396", "[396] 당뇨병용제"),
        "diabetes": ("일반원칙", "[일반원칙] 당뇨병용제"),
        "antithrombotic": ("일반원칙", "[일반원칙] 경구용 항혈전제"),
        "empty": ("219", ""),
        "hypertension": ("일반원칙", "[일반원칙] 고혈압약제"),
        "hypertension-drug": ("214", "[214] 혈압강하제"),
        "cancer": ("일반원칙", "[일반원칙]"),
        "cancer-drug": ("421", "[421] 항악성종양제"),
        "tumor-drug": ("429", "[429] 기타의 종양치료제"),
        "mental-drug": ("117", "[117] 정신신경용제"),
        "cancer-other": ("일반원칙", "[일반원칙]"),
        "later-class": ("218", "[218] 동맥경화용제"),
    }
    for index, (key, title, body, effective) in enumerate(cases, 1):
        sequence = "501" if index in (1, 3, 4) else str(500 + index)
        if index in (3, 4):
            document = documents[0]
        else:
            document = {
                "complete": True,
                "version": {"시행일자": effective, "발령일자": effective, "발령번호": f"{effective[:4]}-1",
                            "행정규칙일련번호": sequence, "행정규칙명": "약제"},
                "attachments": [{"ordinal": 1, "sha256": "a" * 64, "original_name": "별지.hwpx",
                                 "stored_name": "별지.hwpx", "source_url": "https://www.law.go.kr/",
                                 "role": "annex", "format": "hwpx", "size": 0,
                                 "parser_version": "test", "parser_status": "complete"}],
                "entries": [],
            }
            documents.append(document)
        class_no, class_header = headers.get(key, ("219", "[219] 기타"))
        document["entries"].append({
            "block_identity": key, "title": title, "body": body, "action": "변경", "class_no": class_no,
            "class_header": class_header, "attachment_ordinal": 1, "attachment_sha256": "a" * 64,
        })
    documents[0]["attachments"].append({
        **documents[0]["attachments"][0], "ordinal": 2, "sha256": "b" * 64,
        "role": "notice", "original_name": "고시문.hwpx",
    })
    documents[0]["entries"].append({
        "block_identity": "__notice__1", "title": "고시문.hwpx", "body": "Dapagliflozin 경구제",
        "action": "notice", "class_no": "", "class_header": "", "attachment_ordinal": 2,
        "attachment_sha256": "b" * 64,
    })
    for document in documents:
        sequence = document["version"]["행정규칙일련번호"]
        (normalized / f"{sequence}.json").write_text(json.dumps(document), encoding="utf-8")
    monkeypatch.setattr(ingest, "parse_notices", lambda: documents)
    run_ingest()

    product = {
        "complete": True, "item_seq": "202600001", "item_name": "포시가정10밀리그램",
        "entp_name": "시험제약", "main_item_ingr": "다파글리플로진", "main_item_ingr_eng": "Dapagliflozin",
        "permit_date": "20200101", "source_url": "https://nedrug.mfds.go.kr/",
        "revisions": [{"ee_text": "시험", "content_sha256": "a" * 64}],
    }
    permits = normalized.parent / "mfds" / "items"
    permits.mkdir(parents=True)
    (permits / "202600001.json").write_text(json.dumps(product), encoding="utf-8")
    url = "https://www.hira.or.kr/ebooksc/test.pdf"
    series = "hira_onc"
    row = {
        "item_id": "onc-test", "revision_id": "b" * 16, "title": "시험 항암요법",
        "path": ["시험 분류"], "text": "시험 서식의 문구", "action": "baseline",
        "aliases": "편람 본문 표제",
        "status": "snapshot", "valid_from": "20240101", "valid_to": None,
        "source": {"url": url, "locator": {"page": 50}, "notice_no": None,
                   "attachment_sha256": "c" * 64, "baseline_date": "20251001",
                   "attribution": hira_attribution("2025", "시험 책자", url), "end_unknown": True, "partial": True},
    }
    note = dict(unplaced=0, unclassified=0, start_unknown=1, end_unknown=1, partial=0, published_end_unknown=1)
    monkeypatch.setattr(build_site, "load_series", lambda data, name, **kwargs: ([series_document(row, name, **kwargs)], note))
    settings = {"hira_book_mode": "body", "replace_output": False} if body_mode else {}
    build_site.publish(normalized.parent, public, include_series=(series,), **settings)
    if body_mode:
        assert not (tmp_path / "site-build.json").exists()
        database.rename(tmp_path / "preview.db")

    series_row = next(row for row in json.loads((public / "search-index.json").read_text()) if row.get("series"))
    criterion = (public / series_row["page_path"]).read_text()
    assert "2025-10-01 기준 수록" in criterion
    report = search.build_html_report(["항암요법"], [series_row])
    for output in (criterion, report):
        assert "2024-01-01 시행" in output
        assert "2025-10-01 기준 수록" in output
        assert "종료일 미확인" in output and "본문 일부만 확인" in output
        assert url + "#page=50" in output
        assert ("공공누리 제4유형" in output) == body_mode
        assert ("시험 서식의 문구" in output) == body_mode
    assert series_row["book_pages"] == [17, 17]
    assert bool(series_row.get("link_only")) != body_mode
    assert bool(series_row["body"]) == body_mode

    queries = [
        ["\ufeffDAPAGLIFLOZIN", "\t경구제\u00a0"], ["다파글리플로진"], ["포시가정"], ["2025-01-01"],
        ["dapagliflozin", "없는말"], ["경구제", "급여"], ["당뇨병"], ["396"],
        ["혈압강하"], ["항악성종양제"], ["일반원칙"],
        ["종양치료제"], ["부신호르몬제"], ["해독제"], ["최토제·진토제"], ["동맥경화용제"],
        ["방사성 의약품"], ["정신"], ["정신신경용제"], ["당뇨병용제"],
        ["종양치료"], ["기타의 종양치료제"],
        ["편람 본문 표제"], ["시험 서식의 문구"], ["2025-10-01"], ["HIRA 항암요법"],
    ]
    core = Path(__file__).resolve().parents[1] / "drug_criteria" / "site" / "assets" / "search-core.js"
    result = subprocess.run(
        ["node", "-e", """
const {readFileSync} = require('node:fs');
const [corePath, index, documentsIndex, queries] = process.argv.slice(1);
const core = require(corePath);
const rows = JSON.parse(readFileSync(index, 'utf8')).map(core.searchableCriterion);
const documents = JSON.parse(readFileSync(documentsIndex, 'utf8')).map(core.searchableCriterion);
const results = JSON.parse(queries).map(args => {
  const terms = core.searchTerms(args.join(' '));
  const matching = row => terms.some(term => row.searchFields.some(field => field.includes(term)));
  return {
    criteria: core.groupCriteria(rows.filter(matching), terms)
      .map(group => group.map(row => [row.key, row.sequence])),
    documents: documents.filter(matching).map(row => [row.title, row.sequence]),
  };
});
console.log(JSON.stringify(results));
""", str(core), str(public / "search-index.json"), str(public / "documents-index.json"), json.dumps(queries)],
        check=True, capture_output=True, text=True,
    )
    browser = json.loads(result.stdout)
    assert browser[0]["criteria"] == [[["alias", "501"]], [["alpha", "501"], ["alpha", "502"]],
                          [["beta", "501"]], [["recent", "505"]]]
    assert browser[1]["criteria"] and browser[2]["criteria"]
    assert browser[-4]["criteria"][0][0][0] == "hira_onc:onc-test"
    assert bool(browser[-3]["criteria"]) == body_mode
    assert all(result["criteria"][0][0][0] == "hira_onc:onc-test" for result in browser[-2:])
    assert browser[0]["documents"] == [["고시문.hwpx", "501"]]
    assert [group[0][0] for group in browser[6]["criteria"]] == [
        "diabetes", "empagliflozin", "dapagliflozin", "ranibizumab", "aflibercept", "antithrombotic", "empty", "cancer",
    ]
    assert browser[7]["criteria"][0][0][0] == "number"
    assert [group[0][0] for group in browser[8]["criteria"]] == ["hypertension-drug", "hypertension", "hypertension-other"]
    assert [group[0][0] for group in browser[9]["criteria"]] == ["cancer", "cancer-drug", "cancer-other"]
    assert [group[0][0] for group in browser[10]["criteria"]] == [
        "antithrombotic", "cancer-other", "cancer", "diabetes", "hypertension",
    ]
    for index in (11, 20, 21):
        assert [group[0][0] for group in browser[index]["criteria"]] == ["cancer", "tumor-drug", "cancer-other"]
    for index in (12, 13, 16):
        assert [group[0][0] for group in browser[index]["criteria"]] == ["cancer", "cancer-other"]
    assert [group[0][0] for group in browser[14]["criteria"]] == ["cancer-other", "cancer"]
    assert [group[0][0] for group in browser[15]["criteria"]] == ["later-class", "cancer"]
    for index in (17, 18):
        assert [group[0][0] for group in browser[index]["criteria"]] == ["mental-drug", "mental-other", "cancer"]
    assert [group[0][0] for group in browser[19]["criteria"]] == ["diabetes", "empagliflozin", "dapagliflozin", "cancer"]
    for args, expected in zip(queries, browser, strict=True):
        records = search.query(args)
        criteria = [row for row in records if "key" in row]
        documents = [row for row in records if row.get("role")]
        groups = search.group_criteria(criteria, search.search_phrase(args))
        assert [[[row["key"], row["sequence"]] for row in group] for group in groups] == expected["criteria"]
        assert [[row["title"], row["sequence"]] for row in documents] == expected["documents"]

    monkeypatch.setattr("sys.argv", ["search.py", *queries[0], "--no-open"])
    capsys.readouterr()
    search.main()
    console = capsys.readouterr().out
    assert console.splitlines()[0] == "검색 출처: 게시 색인"
    assert "급여기준 4개 · 개정 이력 5건 · 관련 문서 1건" in console
    assert [line[3:] for line in console.splitlines() if line.startswith("== ")] == [
        "Dapagliflozin 경구제 (품명: 포시가정)", "Dapagliflozin\t경구제", "Dapagliflozin\t경구제", "최근 항목",
    ]

    database.unlink(missing_ok=True)
    assert search.query(["다파글리플로진"])
    assert not database.exists()
