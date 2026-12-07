import json
import subprocess
from hashlib import sha256
from pathlib import Path

import pytest

from drug_criteria.cli import build_site, search as command
from drug_criteria.cli.ingest import main as run_ingest
from drug_criteria.contracts.site_series import hira_attribution
from drug_criteria.ingest import drug as ingest
from drug_criteria.search import local as search
from drug_criteria.site.home import render_index_page
from drug_criteria.site.presentation import search_report
from drug_criteria.storage import search_records
from drug_criteria.verify.series import series_document


ASSETS = Path(__file__).resolve().parents[1] / "drug_criteria" / "site" / "assets"


def browser_criterion_groups(public, phrase, pin=None):
    result = subprocess.run(
        ["node", "-e", """
const {readFileSync} = require('node:fs');
const {join} = require('node:path');
const [helpers, publicDir, phrase, pinJson] = process.argv.slice(1);
const {page} = require(helpers);
const pin = JSON.parse(pinJson);
const coverage = pin ? {
  pin,
  fetch: async () => ({
    ok: true, arrayBuffer: async () => new Uint8Array(readFileSync(join(publicDir, pin.content))).buffer,
  }),
} : {};
const {run} = page('', url => url === 'search-index.json' ? JSON.parse(readFileSync(join(publicDir, url))) : [], coverage);
async function results() {
  for (let attempt = 0; attempt < 100; attempt++) {
    if (run("data.criteria.state !== 'loading' && data.coverage.state !== 'loading'")) {
      if (run("data.criteria.state") !== 'ready') throw new Error('기준 색인을 읽을 수 없습니다.');
      const groups = run(`filteredCriteria(searchTerms(${JSON.stringify(phrase)}))`);
      console.log(JSON.stringify(groups.map(group => group.map(row => [row.key, row.sequence]))));
      return;
    }
    await new Promise(resolve => setTimeout(resolve, 5));
  }
  throw new Error('검색 결과를 불러오는 시간이 초과되었습니다.');
}
results().catch(error => { console.error(error); process.exitCode = 1; });
""", str(Path(__file__).with_name("search-ui-helpers.js")), str(public), phrase, json.dumps(pin)],
        check=True, capture_output=True, text=True,
    )
    return json.loads(result.stdout)


def criterion_group_ids(records, phrase):
    matches = search.query([phrase], records)
    groups = search.group_criteria(matches, search.search_phrase([phrase]))
    return [[[row["key"], row["sequence"]] for row in group] for group in groups]


def test_criterion_phrase_fields_match_browser_contract():
    record = {
        "title": "기준 표제", "body": "기준 본문", "class_header": "원래 분류",
        "effective_date": "20250203", "notice_number": "2025-7", "aliases": "제품 별칭",
        "series_label": "고시 계열", "baseline_date": "20241001", "classDisplay": "개정 분류",
    }
    fields = [
        "기준 표제", "기준 본문", "원래 분류", "2025-02-03", "20250203", "고시 제2025-7호",
        "제품 별칭", "고시 계열", "20241001", "2024-10-01", "개정 분류",
    ]
    result = subprocess.run(
        ["node", "-e", """
const core = require(process.argv[1]);
const record = JSON.parse(process.argv[2]);
console.log(JSON.stringify(core.searchableCriterion(record).searchFields));
""", str(ASSETS / "search-core.js"), json.dumps(record)], check=True, capture_output=True, text=True,
    )
    assert list(search.phrase_fields(record)) == json.loads(result.stdout) == fields
    assert all(search.matches(record, phrase) for phrase in fields)


@pytest.mark.parametrize("case", ("class-only", "reordered-pin", "shared-body-match", "invalid-digest"))
def test_class_display_matches_and_ranks_in_browser_and_cli(tmp_path, monkeypatch, capsys, case):
    class_phrase = "정규화 분류"
    cover = {
        "item_id": "classified", "revision_id": "new", "path_display": ["행위", class_phrase],
        "title_display": "분류 일치 기준",
    }
    coverage_path = tmp_path / "coverage" / "phase1.json"
    coverage_path.parent.mkdir()
    coverage = {"schema_version": 1, "benefit_members": [cover], "sources": []}
    contents = json.dumps(coverage).encode()
    digest = sha256(contents).hexdigest()
    coverage_path.write_bytes(contents + b"\n" if case == "invalid-digest" else contents)
    html = render_index_page([], "", coverage=coverage, coverage_bytes=contents)
    if case == "reordered-pin":
        original_pin = f'<meta name="coverage-phase1" content="coverage/phase1.json" data-sha256="{digest}">'
        assert original_pin in html
        html = html.replace(
            original_pin,
            f"<meta data-sha256='{digest}'\n  content='coverage/phase1.json' name='coverage-phase1'>",
        )
    (tmp_path / "index.html").write_text(html, encoding="utf-8")
    base = {"action": "변경", "notice_number": "2025-1", "series": "mohw_benefit", "series_label": "보험급여",
            "body": "기준 본문", "title": "분류 일치 기준", "class_header": "원래 분류", "effective_date": "20250101"}
    classified_body = class_phrase if case == "shared-body-match" else base["body"]
    rows = [
        dict(base, key="classified", sequence="500:new", body=classified_body),
        dict(base, key="classified", sequence="499:old"),
        dict(base, key="title", sequence="498:title", title=class_phrase, effective_date="20240101"),
        dict(base, key="body", sequence="501:body", title="최신 본문 일치 기준", body=class_phrase,
             effective_date="20260101"),
    ]
    (tmp_path / "search-index.json").write_text(json.dumps(rows), encoding="utf-8")
    (tmp_path / "documents-index.json").write_text("[]", encoding="utf-8")
    expected = [[["title", "498:title"]], [["classified", "500:new"]], [["body", "501:body"]]]
    expected_titles = [class_phrase, "분류 일치 기준", "최신 본문 일치 기준"]
    if case == "invalid-digest":
        del expected[1]
        del expected_titles[1]
    pin = {"content": "coverage/phase1.json", "dataset": {"sha256": digest}}
    assert browser_criterion_groups(tmp_path, class_phrase, pin) == expected
    records, _ = search_records.read_published_indexes(tmp_path)
    assert criterion_group_ids(records, class_phrase) == expected

    monkeypatch.setattr(command, "DATA", tmp_path)
    monkeypatch.setattr(search_records, "DB_PATH", tmp_path / "criteria.db")
    monkeypatch.setattr("sys.argv", ["search.py", "--site", str(tmp_path), "--no-open", class_phrase])
    command.main()
    assert [line[3:] for line in capsys.readouterr().out.splitlines() if line.startswith("== ")] == expected_titles


def test_non_string_class_display_preserves_published_body_matches(tmp_path, monkeypatch, capsys):
    phrase = "기준 본문"
    rows = [
        {"key": f"기준 {index}", "title": f"기준 {index}", "body": phrase, "action": "변경",
         "classDisplay": value, "effective_date": "20250101", "notice_number": "2025-1", "sequence": str(index)}
        for index, value in enumerate((False, None, 12345), 1)
    ]
    (tmp_path / "search-index.json").write_text(json.dumps(rows), encoding="utf-8")
    (tmp_path / "documents-index.json").write_text("[]", encoding="utf-8")
    records, _ = search_records.read_published_indexes(tmp_path)
    expected = [[[row["key"], row["sequence"]]] for row in reversed(rows)]
    assert criterion_group_ids(records, phrase) == browser_criterion_groups(tmp_path, phrase) == expected
    assert criterion_group_ids(records, "12345") == browser_criterion_groups(tmp_path, "12345") == []

    monkeypatch.setattr(command, "DATA", tmp_path)
    monkeypatch.setattr(search_records, "DB_PATH", tmp_path / "criteria.db")
    monkeypatch.setattr("sys.argv", ["search.py", "--site", str(tmp_path), "--no-open", phrase])
    command.main()
    assert "급여기준 3개" in capsys.readouterr().out


@pytest.mark.parametrize("body_mode", (False, True))
def test_cli_and_browser_criteria_search_share_phrase_results(tmp_path, monkeypatch, capsys, site_class_names, body_mode):
    normalized = tmp_path / "normalized"
    normalized.mkdir()
    database = tmp_path / "criteria.db"
    public = tmp_path / ("preview" if body_mode else "public")
    monkeypatch.setattr(ingest, "DATA", tmp_path)
    monkeypatch.setattr(ingest, "DB_PATH", database)
    monkeypatch.setattr(ingest, "NORMALIZED", normalized)
    monkeypatch.setattr(search_records, "DB_PATH", database)
    monkeypatch.setattr(command, "DATA", tmp_path)
    monkeypatch.setattr(search_records, "PUBLIC", public)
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
    report = search_report.build_html_report(["항암요법"], [series_row])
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
    result = subprocess.run(
        ["node", "-e", """
const {readFileSync} = require('node:fs');
const [corePath, index, documentsIndex, productsIndex, queries] = process.argv.slice(1);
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
const products = core.buildMfdsIndex(JSON.parse(readFileSync(productsIndex, 'utf8')));
const manufacturerMatches = core.matchMfds(products, core.searchTerms('시험제약'));
console.log(JSON.stringify({results, products: manufacturerMatches.map(([_, row]) => products.seqs[row])}));
""", str(ASSETS / "search-core.js"), str(public / "search-index.json"), str(public / "documents-index.json"),
         str(public / "mfds" / "search-index.json"), json.dumps(queries)],
        check=True, capture_output=True, text=True,
    )
    browser_output = json.loads(result.stdout)
    browser = browser_output["results"]
    assert browser_output["products"] == [202600001]
    assert search.query(["시험제약"]) == []
    assert browser[0]["criteria"] == [[["alpha", "501"], ["alpha", "502"]], [["beta", "501"]],
                                      [["alias", "501"]], [["recent", "505"]]]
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
    command.main()
    console = capsys.readouterr().out
    assert console.splitlines()[0] == "검색 출처: 게시 색인"
    assert "급여기준 4개 · 개정 이력 5건 · 관련 문서 1건" in console
    assert [line[3:] for line in console.splitlines() if line.startswith("== ")] == [
        "Dapagliflozin\t경구제", "Dapagliflozin\t경구제", "Dapagliflozin 경구제 (품명: 포시가정)", "최근 항목",
    ]

    database.unlink(missing_ok=True)
    assert search.query(["다파글리플로진"])
    assert not database.exists()


LOOKUP_FIXTURE = Path(__file__).with_name("fixtures") / "lookup_tiers.json"
SCORING_CONTRACT = Path(search.__file__).parents[1] / "contracts" / "lookup_scoring.json"


def write_lookup(public, lookup, *, digest=None):
    content = json.dumps(lookup, ensure_ascii=False).encode()
    digest = digest or sha256(content).hexdigest()
    (public / "search-lookup.json").write_bytes(content)
    (public / "index.html").write_text(
        f'<meta name="search-lookup" content="search-lookup.json" data-sha256="{digest}">', encoding="utf-8")
    return {"content": "search-lookup.json", "dataset": {"sha256": digest}}


def lookup_site(tmp_path, *, bound=True):
    fixture = json.loads(LOOKUP_FIXTURE.read_text(encoding="utf-8"))
    index = json.dumps(fixture["rows"], ensure_ascii=False).encode()
    (tmp_path / "search-index.json").write_bytes(index)
    (tmp_path / "documents-index.json").write_text("[]", encoding="utf-8")
    fixture["lookup"]["index_sha256"] = sha256(index).hexdigest() if bound else "f" * 64
    return fixture, write_lookup(tmp_path, fixture["lookup"])


def browser_lookup_groups(public, pin, queries):
    result = subprocess.run(
        ["node", "-e", """
const {readFileSync} = require('node:fs');
const {join} = require('node:path');
const [helpers, publicDir, pinJson, queriesJson] = process.argv.slice(1);
const {page, settled} = require(helpers);
const pin = JSON.parse(pinJson);
const lookup = {pin, fetch: async () => ({ok: true, arrayBuffer: async () => new Uint8Array(readFileSync(join(publicDir, pin.content))).buffer})};
const respond = url => url === 'search-index.json' ? JSON.parse(readFileSync(join(publicDir, url))) : [];
(async () => {
  const output = [];
  for (const query of JSON.parse(queriesJson)) {
    const {run} = page('?q=' + encodeURIComponent(query), respond, {}, {lookup});
    for (let attempt = 0; attempt < 200 && !run("data.criteria.state==='ready'&&data.lookup.state==='ready'"); attempt++) {
      await settled();
    }
    if (run("data.lookup.state") !== 'ready') throw new Error('유사 기준 자료를 읽을 수 없습니다.');
    output.push(JSON.parse(run("JSON.stringify(view.criteria.map(group=>[group.tier,group[0].key]))")));
  }
  console.log(JSON.stringify(output));
})().catch(error => { console.error(error); process.exitCode = 1; });
""", str(Path(__file__).with_name("search-ui-helpers.js")), str(public), json.dumps(pin), json.dumps(queries)],
        check=True, capture_output=True, text=True,
    )
    return json.loads(result.stdout)


def cli_lookup_groups(public, query):
    records, _ = search_records.read_published_indexes(public)
    value, problem = search_records.read_published_lookup(public)
    assert problem is None
    lookup = search.checked_lookup(value)
    phrase = search.search_phrase([query])
    by_key = {}
    for record in records:
        by_key.setdefault(record["key"], []).append(record)
    hits = [record for record in records if search.matches(record, phrase)]
    groups = search.rank_criteria(hits, phrase, search.lookup_candidates(lookup, phrase), lambda key: by_key.get(key, []))
    return [[group.tier, group.records[0]["key"]] for group in groups]


def run_cli(monkeypatch, capsys, public, query, *, site=True):
    monkeypatch.setattr(command, "DATA", public)
    monkeypatch.setattr(search_records, "DB_PATH", public / "criteria.db")
    monkeypatch.setattr("sys.argv", ["search.py", *(["--site", str(public)] if site else []), "--no-open", query])
    command.main()
    return capsys.readouterr()


def test_lookup_tiers_match_in_browser_and_cli(tmp_path, monkeypatch, capsys):
    fixture, pin = lookup_site(tmp_path)
    queries = [query for query, _ in fixture["queries"]]
    expected = [groups for _, groups in fixture["queries"]]
    assert any(tier == "semantic" for groups in expected for tier, _ in groups)
    assert browser_lookup_groups(tmp_path, pin, queries) == expected
    assert [cli_lookup_groups(tmp_path, query) for query in queries] == expected

    titles = {row["key"]: row["title"] for row in fixture["rows"]}
    for query, groups in fixture["queries"]:
        output = run_cli(monkeypatch, capsys, tmp_path, query)
        lines = output.out.splitlines()
        assert [line[3:] for line in lines if line.startswith("== ")] == [
            titles[key] + (" · 유사 기준" if tier == "semantic" else "") for tier, key in groups]
        similar = sum(tier == "semantic" for tier, _ in groups)
        header = next(line for line in lines if line.startswith("검색어:"))
        assert f"급여기준 {len(groups) - similar}개" in header
        assert ("유사 기준" in header) == bool(similar)
        assert lines.count(search.SIMILAR_NOTE) == bool(similar)
        report = next(tmp_path.glob("report_*.html")).read_text(encoding="utf-8")
        for path in tmp_path.glob("report_*.html"):
            path.unlink()
        assert report.count("<span class='tier'>유사 기준</span>") == similar
        assert report.count(search.SIMILAR_NOTE) == bool(similar)
        if similar:
            first_similar = titles[next(key for tier, key in groups if tier == "semantic")]
            assert report.index(search.SIMILAR_NOTE) < report.index(first_similar)


def test_lookup_words_and_tier_order_are_shared(tmp_path):
    texts = ["Ｅliquis 5㎎, 엘리퀴스", "당뇨 SGLT2 병용 급여", "엔트레스토 박출률 40% 심부전", "Ⅱ형 ＤＭ", "İstanbul ß",
             "B형간염 C형 ab형 2형"]
    result = subprocess.run(
        ["node", "-e", """
const core = require(process.argv[1]);
console.log(JSON.stringify({words: JSON.parse(process.argv[2]).map(core.lookupWords), tiers: core.MATCH_TIERS,
  label: core.TIER_LABELS.semantic, note: core.SIMILAR_NOTE, limit: core.LOOKUP_LIMIT}));
""", str(ASSETS / "search-core.js"), json.dumps(texts)], check=True, capture_output=True, text=True,
    )
    browser = json.loads(result.stdout)
    assert browser == {"words": [search.lookup_words(text) for text in texts], "tiers": list(search.MATCH_TIERS),
                       "label": search.TIER_LABELS["semantic"], "note": search.SIMILAR_NOTE,
                       "limit": search.LOOKUP_LIMIT}


def test_python_rejects_the_same_malformed_lookups_as_the_browser():
    valid = json.loads(LOOKUP_FIXTURE.read_text(encoding="utf-8"))["lookup"]
    scoring = valid["scoring"]
    assert search.checked_lookup(valid) is valid
    for broken in (
        {**valid, "version": 2}, {**valid, "targets": [["a", "2026-01-01"]]}, {**valid, "targets": [["a", 20260101]]},
        {**valid, "forms": {"injection": [99]}}, {**valid, "forms": {"unknown": [0]}}, {**valid, "generic": [1]},
        {key: value for key, value in valid.items() if key != "formless"},
        {**valid, "scoring": {**scoring, "terms": {**scoring["terms"], "expand_length": 0}}},
        {**valid, "scoring": {**scoring, "forms": {"injection": {"query": [], "title": [], "brand_suffix": []}}}},
        {**valid, "scoring": {**scoring, "classes": {"ending": ""}}},
    ):
        with pytest.raises(ValueError, match="유사 기준 자료 형식"):
            search.checked_lookup(broken)


def test_lookup_scores_match_the_golden_file_and_the_contract():
    from tests import lookup_golden

    contract = json.loads(SCORING_CONTRACT.read_text(encoding="utf-8"))
    assert lookup_golden.GOLDEN_PATH.read_text(encoding="utf-8") == lookup_golden.content()
    assert json.loads(lookup_golden.content())["cases"][0]["lookup"]["scoring"] == contract
    assert json.loads(LOOKUP_FIXTURE.read_text(encoding="utf-8"))["lookup"]["scoring"] == contract


DIRECT_ONLY = ["Metformin 경구제", "당뇨병", "당뇨병용제 병용", "기준 본문", "기타 기준"]


@pytest.mark.parametrize("case, warning", (
    ("unpinned", None),
    ("malformed", "유사 기준 자료 형식을 확인할 수 없어"),
    ("checksum", "유사 기준 자료의 체크섬이 게시 페이지와 달라"),
    ("unbound", "검색에 사용한 색인과 같은 빌드가 아니어서"),
))
def test_cli_without_a_usable_lookup_keeps_direct_tiers(tmp_path, monkeypatch, capsys, case, warning):
    fixture, _ = lookup_site(tmp_path, bound=case != "unbound")
    if case == "unpinned":
        (tmp_path / "index.html").write_text("<title>검색</title>", encoding="utf-8")
    elif case == "malformed":
        write_lookup(tmp_path, {"version": 2})
    elif case == "checksum":
        write_lookup(tmp_path, fixture["lookup"], digest="0" * 64)
    output = run_cli(monkeypatch, capsys, tmp_path, "당뇨병")
    assert [line[3:] for line in output.out.splitlines() if line.startswith("== ")] == DIRECT_ONLY
    assert output.err.count("경고:") == (warning is not None)
    if warning:
        assert warning in output.err


def test_cli_never_pairs_the_public_lookup_with_database_records(tmp_path, monkeypatch, capsys):
    fixture, _ = lookup_site(tmp_path)
    monkeypatch.setattr(search_records, "PUBLIC", tmp_path)
    monkeypatch.setattr(search_records, "search_records",
                        lambda: search_records.SearchSnapshot(fixture["rows"], published=False))
    output = run_cli(monkeypatch, capsys, tmp_path, "당뇨병", site=False)
    assert [line[3:] for line in output.out.splitlines() if line.startswith("== ")] == DIRECT_ONLY
    assert "검색에 사용한 색인과 같은 빌드가 아니어서" in output.err
