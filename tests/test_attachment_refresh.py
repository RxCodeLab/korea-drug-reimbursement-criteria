import json
from email.message import Message
from hashlib import sha256
from http.client import IncompleteRead
from io import BytesIO
from unittest.mock import Mock
from urllib.error import HTTPError, URLError

from pypdf import PdfWriter
import pytest

from drug_criteria.cli import fetch_hira, fetch_law_benefit
from drug_criteria.infra import common
from drug_criteria.infra.attachment_refresh import AttachmentRefresh
from drug_criteria.infra import attachment_refresh
from drug_criteria.sources.hira import cache, guideline
from drug_criteria.sources.hira.boards import checked_board, enrich, save_attachment
from drug_criteria.sources.law import benefit, drug


VERSION = {"행정규칙일련번호": "42", "발령번호": "2026-42", "발령일자": "20261201",
           "시행일자": "20261202", "행정규칙명": benefit.RULE_NAME}
URLS = [f"https://www.law.go.kr/flDownload.do?flSeq={index}" for index in (1, 2)]
def pdf_bytes(width):
    stream = BytesIO()
    writer = PdfWriter()
    writer.add_blank_page(width=width, height=100)
    writer.write(stream)
    return stream.getvalue()


PDF = pdf_bytes(100)
REPLACEMENT = pdf_bytes(101)


def test_attachment_rotation_covers_every_old_file_once_and_recent_each_run(monkeypatch):
    monkeypatch.setattr(attachment_refresh, "today_kst", lambda: "20261206")
    old = [f"file-{index}" for index in range(140)]
    rotation = []
    for run in range(1, 15):
        monkeypatch.setenv("GITHUB_RUN_NUMBER", str(run))
        policy = AttachmentRefresh()
        rotation.extend(identity for identity in old if policy.reason(identity, "20260906", {}) == "rotation")
        assert policy.reason("recent", "20260907", {}) == "recent"
        assert policy.reason("recent", "20260907", {"If-None-Match": '"tag"'}) == "conditional"
    assert sorted(rotation) == sorted(old)


@pytest.fixture
def law_notice(tmp_path, monkeypatch):
    def detail(*, changed=None, names=("첫째.pdf", "둘째.pdf"), urls=URLS):
        return {"AdmRulService": {"행정규칙기본정보": {
            **VERSION, "행정규칙ID": benefit.RULE_ID, **(changed or {}),
        }, "첨부파일": {"첨부파일링크": list(urls), "첨부파일명": list(names)}}}

    request = Mock(return_value=detail())
    download = Mock(return_value=(PDF, {}))
    monkeypatch.setattr(benefit, "BENEFIT_RAW", tmp_path)
    monkeypatch.setattr(benefit, "paused_json", request)
    monkeypatch.setattr(benefit, "require_oc", lambda: "fixture")
    monkeypatch.setattr(benefit.time, "sleep", lambda _: None)
    monkeypatch.setattr(attachment_refresh, "today_kst", lambda: "20261206")
    monkeypatch.setattr(drug, "http_get", download)
    return detail, request, download


@pytest.mark.parametrize("field", ["행정규칙ID", "행정규칙일련번호", "발령번호", "발령일자", "시행일자"])
def test_benefit_rejects_mismatched_detail_twice(law_notice, field):
    detail, request, download = law_notice
    request.return_value = detail(changed={field: "1"})
    with pytest.raises(ValueError, match="판 정보"):
        benefit.fetch_version(VERSION)
    assert request.call_count == 2
    download.assert_not_called()
    assert not benefit.version_dir(VERSION).exists()


def test_benefit_dropped_attachment_requires_review_after_retry(law_notice, monkeypatch):
    detail, request, download = law_notice
    old = benefit.fetch_version(VERSION)
    directory = benefit.version_dir(VERSION)
    meta = directory / "meta.json"
    previous = meta.read_bytes()
    (directory / old[0]["stored_name"]).write_bytes(b"damaged")
    request.reset_mock()
    download.reset_mock()
    request.return_value = detail(names=("둘째.pdf",), urls=URLS[1:])
    with pytest.raises(ValueError, match="철회"):
        benefit.fetch_version(VERSION)
    assert request.call_count == 2
    download.assert_not_called()
    assert meta.read_bytes() == previous
    request.side_effect = [request.return_value, detail()]
    assert benefit.fetch_version(VERSION) == old
    request.side_effect = None
    monkeypatch.setattr(benefit, "REVIEWED_ATTACHMENT_WITHDRAWALS", {("42", old[0]["stored_name"])})
    updated, = benefit.fetch_version(VERSION)
    assert updated["original_name"] == "둘째.pdf"
    assert (directory / old[0]["stored_name"]).exists()


def test_benefit_replaces_same_url_and_reuses_conditional_response(law_notice, capsys):
    _, _, download = law_notice
    refresh = AttachmentRefresh()
    benefit.fetch_version(VERSION, refresh=refresh)
    download.return_value = (REPLACEMENT, {"If-None-Match": '"version-2"'})
    updated = benefit.fetch_version(VERSION, refresh=refresh)
    assert updated[0]["sha256"] == sha256(REPLACEMENT).hexdigest()
    assert (benefit.version_dir(VERSION) / updated[0]["stored_name"]).read_bytes() == REPLACEMENT
    assert "원본 변경 (42/1)" in capsys.readouterr().out
    download.return_value = None
    assert benefit.fetch_version(VERSION, refresh=refresh) == updated
    download.assert_called_with(URLS[1], conditional={"If-None-Match": '"version-2"'}, include_validators=True)
    assert refresh.requests == {"recent": 2, "conditional": 2}
    assert refresh.downloads == {"recent": 2}


@pytest.mark.parametrize("cached", [True, False])
@pytest.mark.parametrize(("error", "reason", "attempts"), [
    (TimeoutError("fixture-secret"), "응답 시간 초과", 3),
    (URLError(ConnectionResetError("fixture-secret")), "연결 실패", 3),
    (IncompleteRead(b"fixture-secret", 1), "응답 본문 전송 중단", 3),
    (HTTPError("https://www.law.go.kr/?OC=fixture-secret", 503, "", Message(), None), "HTTP 503", 3),
    (HTTPError("https://www.law.go.kr/?OC=fixture-secret", 429, "", Message(), None), "HTTP 429", 1),
])
def test_detail_transport_errors_require_verified_cache(law_notice, monkeypatch, tmp_path, capsys,
                                                        cached, error, reason, attempts):
    row = {"id": "17", "title": "항암 공고", "posted": "20261206",
           "url": "https://www.hira.or.kr/?brdBltNo=17"}
    reader = cache.Cache(tmp_path / "hira", publication=True)
    if cached:
        before = benefit.fetch_version(VERSION)
        monkeypatch.setattr(cache, "urlopen", Mock(return_value=hira_response(hira_detail("본문"))))
        entry = enrich(reader, row, "onc")
    law_request = Mock(side_effect=error)
    hira_request = Mock(side_effect=error)
    monkeypatch.setattr(common.urllib.request, "urlopen", law_request)
    monkeypatch.setattr(benefit, "paused_json", common.api_json)
    monkeypatch.setattr(cache, "urlopen", hira_request)
    refresh = AttachmentRefresh()
    if cached:
        assert benefit.fetch_version(VERSION, refresh=refresh) == before
        assert enrich(reader, row, "onc") == entry
        assert refresh.fallbacks == reader.attachments.fallbacks == 1
    else:
        for collect in (lambda: benefit.fetch_version(VERSION, refresh=refresh),
                        lambda: enrich(reader, row, "onc")):
            with pytest.raises(common.TransportError, match=reason):
                collect()
        assert refresh.fallbacks == reader.attachments.fallbacks == 0
    assert law_request.call_count == 6
    assert hira_request.call_count == attempts
    logs = capsys.readouterr().err
    assert "fixture-secret" not in logs
    if cached:
        assert f"보험급여 상세 42 갱신 실패 ({reason})" in logs
        assert f"심평원 상세 onc/17 갱신 실패 ({reason})" in logs


def test_benefit_rejected_detail_cannot_fall_back_on_later_timeout(law_notice):
    detail, request, download = law_notice
    benefit.fetch_version(VERSION)
    download.reset_mock()
    request.side_effect = [detail(names=("첫째.pdf",), urls=URLS[:1]),
                           common.TransportError("GET 요청 실패", "응답 시간 초과")]
    with pytest.raises(ValueError, match="철회"):
        benefit.fetch_version(VERSION)
    download.assert_not_called()


def test_benefit_rotation_timeout_preserves_verified_file(law_notice, monkeypatch):
    detail, request, download = law_notice
    version = {**VERSION, "발령일자": "20250101"}
    request.return_value = detail(changed=version)
    before = benefit.fetch_version(version)
    directory = benefit.version_dir(version)
    saved = {path.name: path.read_bytes() for path in directory.iterdir()}
    refresh = AttachmentRefresh()
    refresh.rotation = int.from_bytes(sha256(f"benefit/42/1/{URLS[0]}".encode()).digest()) % 14
    request_file = Mock(side_effect=TimeoutError())
    monkeypatch.setattr(drug, "http_get", common.http_get)
    monkeypatch.setattr(common.urllib.request, "urlopen", request_file)
    assert benefit.fetch_version(version, refresh=refresh) == before
    assert request_file.call_count == 3 * refresh.requests["rotation"]
    assert refresh.fallbacks == refresh.requests["rotation"] >= 1
    assert {path.name: path.read_bytes() for path in directory.iterdir()} == saved


@pytest.mark.parametrize("failures", [1, 2])
def test_benefit_refresh_limit_blocks_lineage_update(law_notice, monkeypatch, tmp_path, capsys, failures):
    detail, request, _ = law_notice
    versions = [{**VERSION, "행정규칙일련번호": str(i), "발령번호": f"2026-{i}"} for i in range(1, 6)]
    for version in versions:
        request.return_value = detail(changed=version)
        benefit.fetch_version(version)
    by_id = {version["행정규칙일련번호"]: version for version in versions}

    def refresh_detail(_, params):
        if int(params["ID"]) <= failures:
            raise common.TransportError("GET 요청 실패", "응답 시간 초과")
        return detail(changed=by_id[params["ID"]])

    request.side_effect = refresh_detail
    monkeypatch.setattr(AttachmentRefresh, "reason", lambda *_: None)
    monkeypatch.setattr(fetch_law_benefit, "list_versions", lambda: (versions, []))
    path = tmp_path / "versions.json"
    monkeypatch.setattr(fetch_law_benefit, "BENEFIT_VERSIONS", path)
    monkeypatch.setattr(fetch_law_benefit, "BENEFIT_LINEAGE", tmp_path / "lineage.json")
    monkeypatch.setattr("sys.argv", ["fetch_law_benefit"])
    if failures == 1:
        fetch_law_benefit.main()
        assert json.loads(path.read_text()) == versions
    else:
        with pytest.raises(SystemExit, match=r"20%.*2/5"):
            fetch_law_benefit.main()
        assert not path.exists()
    assert f"검증된 캐시 대체 {failures}건" in capsys.readouterr().out


def hira_response(body, etag=None):
    response = BytesIO(body)
    response.headers = Message()
    if etag:
        response.headers["ETag"] = etag
    return response


def hira_detail(body, identity="17", *, attachment=False):
    files = (
        '<div class="fileBox"><ul><li>개정 PDF'
        f"""<a onclick="downLoadBbs('1','{identity}','4','{identity}')">다운로드</a></li></ul></div>"""
    ) if attachment else ""
    return (
        f"<html><body><script>share({{furl : 'https://www.hira.or.kr/?brdBltNo={identity}'}});</script>"
        '<div class="title">항암 공고</div><ul class="writer"><li>2026-12-06</li></ul>'
        f'<div class="view">{body}</div>{files}</body></html>'
    ).encode()


@pytest.mark.parametrize(("issued", "etag"), [("20250101", None), ("20261201", None),
                                             ("20250101", '"old"')])
def test_hira_attachment_refresh_timeout_preserves_verified_file(tmp_path, monkeypatch, issued, etag):
    monkeypatch.setattr(cache, "today_kst", lambda: "20261206")
    monkeypatch.setattr(cache.time, "sleep", lambda _: None)
    request = Mock(return_value=hira_response(PDF, etag))
    monkeypatch.setattr(cache, "urlopen", request)
    url, name = "https://www.hira.or.kr/download", "attachment.bin"
    reader = cache.Cache(tmp_path, publication=True)
    reader.attachments.rotation = int.from_bytes(sha256(f"hira/{name}/{url}".encode()).digest()) % 14
    assert reader.get(url, name, attachment_date=issued) == PDF
    saved = {path.name: path.read_bytes() for path in tmp_path.iterdir()}
    request.side_effect = TimeoutError()
    assert reader.get(url, name, attachment_date=issued) == PDF
    assert reader.attachments.fallbacks == 1
    assert request.call_count == 4
    assert {path.name: path.read_bytes() for path in tmp_path.iterdir()} == saved


@pytest.mark.parametrize("timeout", [False, True])
def test_hira_changed_detail_downloads_attachment_without_old_validator(tmp_path, monkeypatch, timeout):
    monkeypatch.setattr(cache, "today_kst", lambda: "20261206")
    monkeypatch.setattr(cache.time, "sleep", lambda _: None)
    reader = cache.Cache(tmp_path, publication=True)
    row = {"id": "17", "title": "항암 공고", "posted": "20261206",
           "url": "https://www.hira.or.kr/?brdBltNo=17"}
    request = Mock(side_effect=[
        hira_response(hira_detail("기존", attachment=True)), hira_response(PDF, '"old"'),
        hira_response(hira_detail("변경", attachment=True)),
        *([TimeoutError()] * 3 if timeout else [hira_response(REPLACEMENT, '"new"')]),
    ])
    monkeypatch.setattr(cache, "urlopen", request)
    before = enrich(reader, row, "onc")
    attachment, = before["attachments"]
    prior = save_attachment(reader, "onc", row, attachment, before["detail_sha256"])
    after = enrich(reader, row, "onc")
    assert before["detail_sha256"] != after["detail_sha256"]
    attachment, = after["attachments"]
    updated = save_attachment(reader, "onc", row, attachment, after["detail_sha256"])
    assert request.call_args.args[0].get_header("If-none-match") is None
    receipt = json.loads((tmp_path / f"{prior['file']}.cache.json").read_text())
    if timeout:
        assert "error" in updated
        assert reader.attachments.fallbacks == 0
        assert receipt["revision"]["detail_sha256"] == before["detail_sha256"]
        assert (tmp_path / prior["file"]).read_bytes() == PDF
        return
    assert updated["file"] == prior["file"]
    assert updated["sha256"] == sha256(REPLACEMENT).hexdigest()
    assert receipt["revision"]["detail_sha256"] == after["detail_sha256"]
    assert receipt["validators"] == {"If-None-Match": '"new"'}


def test_hira_dropped_attachment_cannot_fall_back_on_later_timeout(tmp_path, monkeypatch):
    monkeypatch.setattr(cache, "today_kst", lambda: "20261206")
    monkeypatch.setattr(cache.time, "sleep", lambda _: None)
    reader = cache.Cache(tmp_path, publication=True)
    row = {"id": "17", "title": "항암 공고", "posted": "20261206",
           "url": "https://www.hira.or.kr/?brdBltNo=17"}
    original = hira_detail("본문", attachment=True)
    request = Mock(side_effect=[hira_response(original), hira_response(hira_detail("본문")),
                               TimeoutError(), TimeoutError(), TimeoutError()])
    monkeypatch.setattr(cache, "urlopen", request)
    enrich(reader, row, "onc")
    with pytest.raises(ValueError, match="첨부가 누락"):
        enrich(reader, row, "onc", min_attachments=1)
    assert reader.attachments.fallbacks == 0
    assert (tmp_path / "onc/17.html").read_bytes() == original


@pytest.mark.parametrize("failures", [1, 2])
def test_hira_refresh_limit_blocks_manifest_update(tmp_path, monkeypatch, failures):
    monkeypatch.setattr(cache, "today_kst", lambda: "20261206")
    monkeypatch.setattr(cache.time, "sleep", lambda _: None)
    rows = [{"id": str(i), "title": "항암 공고", "posted": "20261206", "notice_no": None,
             "url": f"https://www.hira.or.kr/?brdBltNo={i}"} for i in range(1, 6)]
    monkeypatch.setattr(fetch_hira, "ONC_DIGEST", sha256(PDF).hexdigest())
    monkeypatch.setattr(fetch_hira, "compilation_history", lambda _: {})
    monkeypatch.setattr(fetch_hira, "checked_board", lambda _, folder, *a, **k:
                        (len(rows), rows) if folder == "onc" else (0, []))
    monkeypatch.setattr(fetch_hira, "collect_guideline_list", lambda *_, **__: [])
    monkeypatch.setattr(fetch_hira, "apply_history", lambda entry, _: entry)
    refreshing = False

    def respond(request, **_):
        if request.full_url == fetch_hira.COMPILATION_URL:
            return hira_response(PDF)
        identity = request.full_url.rsplit("=", 1)[-1]
        if refreshing and int(identity) <= failures:
            raise TimeoutError()
        return hira_response(hira_detail("갱신" if refreshing else "본문", identity))

    monkeypatch.setattr(cache, "urlopen", respond)
    fetch_hira.collect(cache.Cache(tmp_path, publication=True))
    before = (tmp_path / "onc.json").read_bytes()
    reader = cache.Cache(tmp_path, publication=True)
    monkeypatch.setattr(reader.attachments, "reason", lambda *_: None)
    refreshing = True
    if failures == 1:
        fetch_hira.collect(reader)
        assert (tmp_path / "onc.json").read_bytes() != before
    else:
        with pytest.raises(ValueError, match=r"20%.*2/5"):
            fetch_hira.collect(reader)
        assert (tmp_path / "onc.json").read_bytes() == before
    assert reader.attachments.fallbacks == failures


def test_hira_attachment_replaces_same_url_with_no_validators(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(cache, "today_kst", lambda: "20261206")
    monkeypatch.setattr(cache.time, "sleep", lambda _: None)
    monkeypatch.setattr(cache, "http_get", Mock(side_effect=[(PDF, None, {}), (REPLACEMENT, None, {})]))
    reader = cache.Cache(tmp_path, publication=True)
    url = "https://www.hira.or.kr/download"
    assert reader.get(url, "attachment.bin", attachment_date="20261201") == PDF
    assert reader.get(url, "attachment.bin", attachment_date="20261201") == REPLACEMENT
    assert (tmp_path / "attachment.bin").read_bytes() == REPLACEMENT
    assert reader.attachments.downloads == {"recent": 1}
    assert "심평원 첨부 원본 변경" in capsys.readouterr().out


@pytest.mark.parametrize(("address", "filename", "issued"), [
    (fetch_hira.COMPILATION_URL, fetch_hira.COMPILATION, "20260105"),
    (fetch_hira.GUIDELINE_URL, fetch_hira.GUIDELINE_BOOK, "20260811"),
])
def test_hira_pinned_book_recheck_preserves_reviewed_bytes(tmp_path, monkeypatch, address, filename, issued):
    monkeypatch.setattr(cache.time, "sleep", lambda _: None)
    monkeypatch.setattr(cache, "today_kst", lambda: "20261206")
    request = Mock(return_value=(PDF, None, {}))
    monkeypatch.setattr(cache, "http_get", request)
    reader = cache.Cache(tmp_path, publication=True)
    pinned = sha256(PDF).hexdigest()
    assert reader.get(address, filename, pinned_sha256=pinned, attachment_date=issued) == PDF
    receipt = (tmp_path / filename).with_suffix(".pdf.cache.json")
    before = receipt.read_bytes()
    request.return_value = (REPLACEMENT, None, {})
    reader.attachments.rotation = int.from_bytes(sha256(f"hira/{filename}/{address}".encode()).digest()) % 14
    with pytest.raises(ValueError, match="재검토"):
        reader.get(address, filename, pinned_sha256=pinned, attachment_date=issued)
    assert (tmp_path / filename).read_bytes() == PDF
    assert receipt.read_bytes() == before
    assert request.call_count == 2


def board_page(total, page, last, ids):
    rows = "".join(f'<tr><td class="col-tit"><a href="/?brdBltNo={identity}">공고</a></td></tr>'
                   for identity in ids)
    return f'<p class="total-txt">{total} 건 [{page}/{last}페이지]</p>{rows}'


@pytest.mark.parametrize("second", [
    board_page(30, 2, 2, [31]),
    board_page(31, 2, 2, [30]),
    board_page(31, 2, 2, []),
    board_page(31, 1, 2, [31]),
    board_page(31, 2, 3, [31]),
])
def test_hira_board_retries_whole_inconsistent_listing(second):
    first = board_page(31, 1, 2, range(1, 31))
    last = board_page(31, 2, 2, [31])
    reader = Mock()
    reader.html.side_effect = [first, second, first, last]
    total, rows = checked_board(reader, "onc", str)
    assert (total, len(rows)) == (31, 31)
    assert [call.args[0] for call in reader.html.call_args_list] == ["1", "2", "1", "2"]
    assert [call.kwargs["force"] for call in reader.html.call_args_list] == [False, False, True, True]
    reader.html.side_effect = [first, second, first, second]
    with pytest.raises(ValueError):
        checked_board(reader, "onc", str)


def test_hira_board_retries_when_previously_verified_id_disappears():
    reader = Mock()
    reader.html.return_value = board_page(1, 1, 1, [1])
    with pytest.raises(ValueError, match="기존 ID"):
        checked_board(reader, "onc", str, required_ids={"2"})
    assert reader.html.call_count == 2


def test_hira_guideline_rejects_duplicate_rows_and_refetches(monkeypatch):
    reader = Mock()
    reader.html.return_value = "goTabMove('09')<em>(2건)</em>"
    monkeypatch.setattr(guideline, "guideline_rows", Mock(side_effect=[
        [{"id": "1"}, {"id": "1"}], [{"id": "1"}, {"id": "2"}],
    ]))
    assert [row["id"] for row in guideline.collect_guideline_list(reader)] == ["1", "2"]
    assert reader.html.call_count == 2


def test_old_dated_new_hira_notice_downloads_mandatory_full_text(tmp_path, monkeypatch):
    reader = Mock(root=tmp_path, publication=True, served={})
    head = {"id": "first", "notice_no": "2025-1", "title": "공고", "posted": "20250925"}
    known = dict(head, id="known", posted="20191201")
    unseen = dict(known, id="unseen")
    (tmp_path / "onc.json").write_text(json.dumps([head, known]))
    monkeypatch.setattr(fetch_hira, "compilation_history", lambda _: {})
    monkeypatch.setattr(fetch_hira, "checked_board", lambda _, folder, *a, **k:
                        (3, [head, known, unseen]) if folder == "onc" else (0, []))
    monkeypatch.setattr(fetch_hira, "collect_guideline_list", lambda *_, **__: [])
    attachment = {"ordinal": "1", "role": "full", "url": "https://www.hira.or.kr/download"}
    monkeypatch.setattr(fetch_hira, "enrich", lambda _, row, folder, **options: {
        **row, "effective_dates": [row["posted"]], "attachments": [attachment],
    })
    saved = Mock(side_effect=lambda c, folder, row, item, digest: {**item, "file": f"{row['id']}.bin"})
    monkeypatch.setattr(fetch_hira, "save_attachment", saved)
    monkeypatch.setattr(fetch_hira, "apply_history", lambda entry, _: entry)
    fetch_hira.collect(reader)
    assert [call.args[2]["id"] for call in saved.call_args_list] == ["first", "known", "unseen"]
    rows = {row["id"]: row for row in json.loads((tmp_path / "onc.json").read_text())}
    assert rows["unseen"]["full_attachments_required"] is True
    assert rows["known"]["attachments"][0]["file"] == "known.bin"
    assert "full_attachments_required" not in rows["known"]
    saved.side_effect = lambda c, folder, row, item, digest: {**item, "error": "첨부 수집 실패"}
    with pytest.raises(ValueError, match="필수 첨부"):
        fetch_hira.collect(reader)


def test_publication_verifier_rejects_skipped_mandatory_oncology_full_text(tmp_path):
    from drug_criteria.sources.hira.boards import detail_attachments, notice_detail_hash
    from drug_criteria.verify.series import hira_origins

    row = {"id": "17", "title": "항암 공고", "posted": "20191201", "url": "https://www.hira.or.kr/?brdBltNo=17"}
    html = (
        '<html><body><script>var item = {furl : "unused"};</script>'
        "<script>share({furl : 'https://www.hira.or.kr/?brdBltNo=17'});</script>"
        '<div class="title">항암 공고</div><ul class="writer"><li>2019-12-01</li></ul>'
        '<div class="view">본문</div><div class="fileBox"><ul><li>공고 전문'
        """<a onclick="downLoadBbs('1','17','4','17')">다운로드</a></li></ul></div></body></html>"""
    )
    root = tmp_path / "raw_hira"
    root.mkdir()
    (root / "17.html").write_text(html)
    (root / "listings.json").write_text(json.dumps({"onc": [row]}))
    (root / "onc.json").write_text(json.dumps([{
        **row, "html": "17.html", "detail_sha256": notice_detail_hash(html, "onc"),
        "full_attachments_required": True, "attachments": list(detail_attachments(html, "onc")),
    }]))
    with pytest.raises(ValueError, match="첨부 수집 실패"):
        hira_origins(tmp_path, "hira_onc")
