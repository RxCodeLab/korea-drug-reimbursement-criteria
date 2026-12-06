from email.message import Message
from io import BytesIO
from urllib.error import HTTPError, URLError

import pytest

from drug_criteria.sources.hira import cache


class Response(BytesIO):
    headers = Message()


def failing_then(errors, monkeypatch):
    calls = []

    def fake(*_args, **_kwargs):
        calls.append(1)
        if len(calls) <= len(errors):
            raise errors[len(calls) - 1]
        return Response(b"ok")

    monkeypatch.setattr(cache, "urlopen", fake)
    monkeypatch.setattr(cache.time, "sleep", lambda _seconds: None)
    return calls


def test_transient_failures_are_retried(monkeypatch):
    calls = failing_then([URLError("reset"), TimeoutError()], monkeypatch)
    assert cache.http_get("https://www.hira.or.kr/x")[0] == b"ok"
    assert len(calls) == 3


def test_persistent_failure_raises_after_three_attempts(monkeypatch):
    calls = failing_then([URLError("reset")] * 3, monkeypatch)
    with pytest.raises(RuntimeError, match="HIRA 응답 요청 실패"):
        cache.http_get("https://www.hira.or.kr/x")
    assert len(calls) == 3


@pytest.mark.parametrize("code", [401, 403, 429])
def test_blocking_responses_are_not_retried(monkeypatch, code):
    calls = failing_then([HTTPError("https://www.hira.or.kr/x", code, "blocked", Message(), None)], monkeypatch)
    with pytest.raises(RuntimeError):
        cache.http_get("https://www.hira.or.kr/x")
    assert len(calls) == 1


def test_failed_attachment_download_reports_collection_failure(tmp_path):
    import json

    from drug_criteria.verify.series import hira_origins

    root = tmp_path / "raw_hira"
    (root / "guideline").mkdir(parents=True)
    (root / "guideline" / "1.html").write_text(
        '<html><body><div class="title">심사지침</div><ul class="writer"><li>관련근거 예시 게시일 2025-09-25</li></ul>'
        '<div class="view">본문</div></body></html>', encoding="utf-8",
    )
    row = {"id": "1", "url": "https://www.hira.or.kr/1", "html": "guideline/1.html",
           "attachments": [{"ordinal": 1, "role": "amendment", "error": "HIRA 응답 요청 실패"}]}
    listed = [{"id": "1", "url": row["url"], "title": "심사지침", "posted": "20250925", "reference": "예시"}]
    (root / "guideline.json").write_text(json.dumps([row]), encoding="utf-8")
    (root / "guideline_amendment.json").write_text(json.dumps([]), encoding="utf-8")
    (root / "listings.json").write_text(json.dumps({"guideline": listed, "guideline_search": listed}), encoding="utf-8")
    with pytest.raises(ValueError, match="심평원 첨부 수집 실패"):
        hira_origins(tmp_path, "hira_guideline")


def test_valid_cached_detail_is_revalidated_with_etag(monkeypatch, tmp_path):
    headers = []
    address = "https://www.hira.or.kr/notice"
    name = "onc/1.html"

    def request(req, **_kwargs):
        headers.append(req.get_header("If-none-match"))
        if len(headers) == 1:
            response = Response(b"<html>example</html>")
            response.headers = Message()
            response.headers["ETag"] = '"example"'
            return response
        raise HTTPError(address, 304, "", Message(), None)

    monkeypatch.setattr(cache, "urlopen", request)
    monkeypatch.setattr(cache.time, "sleep", lambda _seconds: None)
    reader = cache.Cache(tmp_path, publication=True)
    assert reader.get(address, name) == b"<html>example</html>"
    assert reader.get(address, name) == b"<html>example</html>"
    assert headers == [None, '"example"']


@pytest.mark.parametrize("html", [
    '<html><body>점검 중</body></html>',
    '<html><body><div class="title">항암 공고</div><ul class="writer">2026-12-06</ul>'
    '<div class="view">본문</div>',
    '<html><body><script>share({furl:"https://www.hira.or.kr/?brdBltNo=2"});</script>'
    '<div class="title">항암 공고</div><ul class="writer">2026-12-06</ul><div class="view">본문</div></body></html>',
])
def test_invalid_hira_detail_is_retried_and_never_accepted_from_cache(monkeypatch, tmp_path, html):
    from drug_criteria.infra.checked_files import write_checked_json
    from drug_criteria.sources.hira.boards import enrich

    row = {"id": "1", "title": "항암 공고", "posted": "20261206", "url": "https://www.hira.or.kr/notice"}
    attempts = []

    def request(address, **_options):
        attempts.append(address)
        return html.encode(), None

    monkeypatch.setattr(cache, "http_get", request)
    monkeypatch.setattr(cache.time, "sleep", lambda _seconds: None)
    with pytest.raises(ValueError, match="상세 구조"):
        enrich(cache.Cache(tmp_path, publication=True), row, "onc")
    assert attempts == [row["url"]] * 3
    assert not list(tmp_path.rglob("*"))

    path = tmp_path / "onc/1.html"
    path.parent.mkdir()
    path.write_bytes(html.encode())
    write_checked_json(path.with_suffix(".html.cache.json"),
                       cache.Cache.receipt(row["url"], row, html.encode(), None))
    with pytest.raises(FileNotFoundError, match="검증"):
        enrich(cache.Cache(tmp_path, offline=True, publication=True), row, "onc")


def test_notice_rotation_checks_recent_and_each_old_detail_once(monkeypatch, tmp_path):
    row = {"id": "123", "posted": "20221205"}
    monkeypatch.setattr(cache, "today_kst", lambda: "20261206")
    selected = []
    for run in range(1, 8):
        monkeypatch.setenv("GITHUB_RUN_NUMBER", str(run))
        reader = cache.Cache(tmp_path, publication=True)
        assert reader.refresh_notice({**row, "posted": "20241206"})
        selected.append(reader.refresh_notice(row))
    assert selected.count(True) == 1
