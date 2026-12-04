import json
import subprocess
from pathlib import Path

from drug_criteria.site import build as build_site
from drug_criteria.ingest import drug as ingest
from drug_criteria.search import local as search


def test_cli_and_browser_criteria_search_share_phrase_results(tmp_path, monkeypatch, capsys):
    normalized = tmp_path / "normalized"
    normalized.mkdir()
    database = tmp_path / "criteria.db"
    public = tmp_path / "public"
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
    ]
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
        document["entries"].append({
            "block_identity": key, "title": title, "body": body, "action": "변경", "class_no": "219",
            "class_header": "[219] 기타", "attachment_ordinal": 1, "attachment_sha256": "a" * 64,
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
    ingest.main()

    product = {
        "complete": True, "item_seq": "202600001", "item_name": "포시가정10밀리그램",
        "entp_name": "시험제약", "main_item_ingr": "다파글리플로진", "main_item_ingr_eng": "Dapagliflozin",
        "permit_date": "20200101", "source_url": "https://nedrug.mfds.go.kr/",
        "revisions": [{"ee_text": "시험", "content_sha256": "a" * 64}],
    }
    monkeypatch.setattr(build_site, "NORMALIZED", normalized)
    monkeypatch.setattr(build_site, "DB_PATH", database)
    monkeypatch.setattr(build_site, "PUBLIC", public)

    def build_mfds_public(products, *, public):
        products.append(product)
        return [], ""

    monkeypatch.setattr(build_site, "build_mfds_public", build_mfds_public)
    build_site.main()

    queries = [
        ["\ufeffDAPAGLIFLOZIN", "\t경구제\u00a0"], ["다파글리플로진"], ["포시가정"], ["2025-01-01"],
        ["dapagliflozin", "없는말"], ["경구제", "급여"],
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
    assert browser[0]["documents"] == [["고시문.hwpx", "501"]]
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

    database.unlink()
    assert search.query(["다파글리플로진"])
    assert not database.exists()
