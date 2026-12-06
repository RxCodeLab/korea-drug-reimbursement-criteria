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
    (root / "guideline" / "1.html").write_text("<html></html>", encoding="utf-8")
    row = {"id": "1", "url": "https://www.hira.or.kr/1", "html": "guideline/1.html",
           "attachments": [{"ordinal": 1, "role": "amendment", "error": "HIRA 응답 요청 실패"}]}
    listed = [{"id": "1", "url": row["url"]}]
    (root / "guideline.json").write_text(json.dumps([row]), encoding="utf-8")
    (root / "guideline_amendment.json").write_text(json.dumps([]), encoding="utf-8")
    (root / "listings.json").write_text(json.dumps({"guideline": listed, "guideline_search": listed}), encoding="utf-8")
    with pytest.raises(ValueError, match="심평원 첨부 수집 실패"):
        hira_origins(tmp_path, "hira_guideline")
